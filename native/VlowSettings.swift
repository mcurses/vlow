// Settings window: a System Settings–style grouped form built with SwiftUI.
//
// Compiled into dist/libVlowGlass.dylib together with VlowGlass.swift and
// driven from Python (vlow/settings_window.py). Python hands over the current
// configuration as JSON and a target/selector; every change made in the
// window is debounced and sent back as JSON to that selector, where Python
// writes config.toml and applies the change live. No Save button — like
// System Settings, edits take effect as you make them.

import AppKit
import Combine
import SwiftUI

struct LocalModelInfo: Codable, Equatable {
    var key = ""
    var name = ""
    var size = ""
    var blurb = ""
}

struct SettingsData: Codable, Equatable {
    var hotkey = "fn"
    var mode = "toggle"
    var repaste_hotkey = ""  // pynput spec ("<ctrl>+<cmd>+v"); empty = no shortcut
    var paste_to_origin_app = true
    var return_focus_after_paste = true
    var hold_to_stream = true
    var tap_to_record = "double"  // double | single
    var stream_to_start_tab = false
    var backend = "mlx"
    var local_model = "whisper-large-v3"
    var auto_threshold_sec: Double = 60
    var assemblyai_api_key = ""
    var aai_language = ""
    var aai_region = "eu"  // eu | us
    var aai_keep_remote = false
    var known_words: [String] = []
    var check_updates = true
    var install_updates_when_idle = false
    var last_auto_update = ""
    var start_at_login = false
    var cli_state = "ok"  // ok | missing | stale | foreign | unavailable
    var cli_link = ""
    var cli_on_path = true
    var cli_path_line = ""
    var config_path = ""
    var app_version = ""
    var fn_key_action = ""  // what macOS itself does on a Globe press; "" = nothing
    var recordings_dir = ""
    var recordings_kept = 3
    var board = ""  // the vinea board the running vlow feeds; "" = none
    var board_unavailable = ""  // why there can be no board, "" when there can
    var board_default = ""
    var board_question = ""
    var local_models: [LocalModelInfo] = []  // read-only, from local_models.py
}

struct ModelStatus: Codable, Equatable {
    var model = ""  // LocalModelInfo.key
    var state = "unknown"  // missing | downloading | ready | error
    var progress: Double = 0
    var detail = ""
}

struct UpdateProgress: Codable, Equatable {
    var visible = false
    var fraction: Double? = nil  // nil while visible → indeterminate bar
}

struct KnownWord: Identifiable, Equatable {
    let id = UUID()
    var text: String
}

@objc(VlowSettingsModel)
public final class VlowSettingsModel: NSObject, ObservableObject {
    @Published var data = SettingsData()
    @Published var words: [KnownWord] = []
    @Published var modelStatus: [String: ModelStatus] = [:]  // by model key
    @Published var updateStatus = ""
    @Published var updateProgress = UpdateProgress()
    var onChange: ((String) -> Void)?
    var onAction: ((String) -> Void)?

    private var lastJSON = ""
    private var bag = Set<AnyCancellable>()

    override init() {
        super.init()
        Publishers.CombineLatest($data, $words)
            .debounce(for: .milliseconds(250), scheduler: RunLoop.main)
            .sink { [weak self] data, words in self?.emit(data, words) }
            .store(in: &bag)
    }

    func load(json: String) {
        guard let raw = json.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(SettingsData.self, from: raw)
        else { return }
        data = parsed
        words = parsed.known_words.map { KnownWord(text: $0) }
        lastJSON = canonical(parsed) ?? ""
    }

    private func canonical(_ d: SettingsData) -> String? {
        let enc = JSONEncoder()
        enc.outputFormatting = [.sortedKeys]
        guard let out = try? enc.encode(d) else { return nil }
        return String(decoding: out, as: UTF8.self)
    }

    private func emit(_ data: SettingsData, _ words: [KnownWord]) {
        var out = data
        out.known_words = words.map { $0.text.trimmingCharacters(in: .whitespaces) }
            .filter { !$0.isEmpty }
        guard let json = canonical(out), json != lastJSON else { return }
        lastJSON = json
        onChange?(json)
    }
}

/// Records a keyboard shortcut and stores it as a pynput hotkey spec
/// ("<ctrl>+<cmd>+v"), the format `keyboard.GlobalHotKeys` in vlow/replay.py
/// parses. Click to record, press the combination (Escape cancels), the
/// x clears it.
private struct ShortcutRecorder: View {
    @Binding var spec: String
    @State private var recording = false
    @State private var monitor: Any?

    // pynput key names → the glyph macOS uses for them.
    private static let glyphs: [String: String] = [
        "ctrl": "⌃", "alt": "⌥", "shift": "⇧", "cmd": "⌘",
        "space": "Space", "enter": "↩", "tab": "⇥", "backspace": "⌫", "delete": "⌦",
        "esc": "⎋", "left": "←", "right": "→", "up": "↑", "down": "↓",
        "home": "↖", "end": "↘", "page_up": "⇞", "page_down": "⇟",
    ]
    // NSEvent key codes for keys that have no printable character.
    private static let specialKeys: [UInt16: String] = [
        49: "space", 36: "enter", 76: "enter", 48: "tab", 51: "backspace", 117: "delete",
        123: "left", 124: "right", 125: "down", 126: "up",
        115: "home", 119: "end", 116: "page_up", 121: "page_down",
        122: "f1", 120: "f2", 99: "f3", 118: "f4", 96: "f5", 97: "f6", 98: "f7", 100: "f8",
        101: "f9", 109: "f10", 103: "f11", 111: "f12", 105: "f13", 107: "f14", 113: "f15",
        106: "f16", 64: "f17", 79: "f18", 80: "f19",
    ]

    static func display(_ spec: String) -> String {
        spec.split(separator: "+").map { part -> String in
            let name = part.trimmingCharacters(in: CharacterSet(charactersIn: "<>"))
            if let g = glyphs[name] { return g }
            return name.uppercased()
        }.joined()
    }

    var body: some View {
        HStack(spacing: 6) {
            Button {
                recording ? stop() : start()
            } label: {
                Text(recording ? "Press keys…" : (spec.isEmpty ? "Record Shortcut" : Self.display(spec)))
                    .frame(minWidth: 110)
                    .foregroundStyle(recording ? .secondary : .primary)
            }
            if !spec.isEmpty && !recording {
                Button {
                    spec = ""
                } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                }
                .buttonStyle(.borderless)
                .help("Remove the shortcut")
            }
        }
        .onDisappear { stop() }
    }

    private func start() {
        recording = true
        monitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            if event.keyCode == 53 {  // Escape cancels
                stop()
                return nil
            }
            if let parsed = Self.parse(event) {
                spec = parsed
                stop()
                return nil
            }
            NSSound.beep()  // needs a modifier + a real key
            return nil
        }
    }

    private func stop() {
        if let m = monitor { NSEvent.removeMonitor(m) }
        monitor = nil
        recording = false
    }

    /// nil when the event isn't usable as a global shortcut.
    static func parse(_ event: NSEvent) -> String? {
        parse(keyCode: event.keyCode, flags: event.modifierFlags, characters: event.charactersIgnoringModifiers)
    }

    static func parse(keyCode: UInt16, flags rawFlags: NSEvent.ModifierFlags, characters: String?) -> String? {
        let flags = rawFlags.intersection(.deviceIndependentFlagsMask)
        var parts: [String] = []
        if flags.contains(.control) { parts.append("<ctrl>") }
        if flags.contains(.option) { parts.append("<alt>") }
        if flags.contains(.shift) { parts.append("<shift>") }
        if flags.contains(.command) { parts.append("<cmd>") }
        // Shift alone would swallow ordinary typing; require a real modifier.
        guard parts.contains(where: { $0 != "<shift>" }) else { return nil }

        if let special = specialKeys[keyCode] {
            parts.append("<\(special)>")
            return parts.joined(separator: "+")
        }
        guard let chars = characters?.lowercased(),
              chars.count == 1,
              let ch = chars.first,
              ch != "+", !ch.isWhitespace, !ch.isNewline,
              ch.isLetter || ch.isNumber || ch.isPunctuation || ch.isSymbol
        else { return nil }
        parts.append(String(ch))
        return parts.joined(separator: "+")
    }
}

private struct SettingsView: View {
    @ObservedObject var model: VlowSettingsModel
    @State private var selectedWord: KnownWord.ID?
    @FocusState private var focusedWord: KnownWord.ID?

    /// Mirrors VlowApp._streaming_engine: only Parakeet can stream on-device,
    /// and an explicit on-device backend never silently falls back to cloud.
    private var streamTarget: String {
        if model.data.local_model == "parakeet-tdt-0.6b-v3" && model.data.backend != "assemblyai" {
            return "on-device"
        }
        return model.data.backend == "mlx" ? "unavailable" : "AssemblyAI"
    }

    private var hotkeyName: String {
        switch model.data.hotkey {
        case "right_opt": return "Right Option"
        case "left_opt": return "Left Option"
        case "right_cmd": return "Right Command"
        default: return "Fn"
        }
    }

    private var tapWord: String {
        model.data.tap_to_record == "single" ? "Tap" : "Double-tap"
    }

    /// Deleting gigabytes deserves a question first; the actual removal
    /// happens in Python ("removeModel:<key>").
    private func confirmRemove(_ m: LocalModelInfo, detail: String) {
        let alert = NSAlert()
        alert.messageText = "Remove \(m.name)?"
        alert.informativeText = "\(detail). The files are deleted from ~/.cache/huggingface; you can download the model again any time."
        alert.alertStyle = .warning
        alert.addButton(withTitle: "Remove")
        alert.addButton(withTitle: "Cancel")
        alert.buttons.first?.hasDestructiveAction = true
        if alert.runModal() == .alertFirstButtonReturn {
            model.onAction?("removeModel:\(m.key)")
        }
    }

    private var cliFooter: String {
        switch model.data.cli_state {
        case "ok" where !model.data.cli_on_path:
            return "vlow is linked at \(model.data.cli_link), but that folder is "
                + "not on your PATH, so the shell cannot find it yet. Add the line "
                + "above to ~/.zshrc and open a new terminal."
        case "ok":
            return "vlow transcribe recording.m4a works in any terminal. "
                + "Linked at \(model.data.cli_link)."
        case "foreign":
            return "Something that vlow did not create already sits at "
                + "\(model.data.cli_link). Replacing it overwrites that file."
        default:
            return "Puts a vlow symlink in ~/.local/bin so you can transcribe "
                + "files, follow the log and restart vlow from a terminal. "
                + "No admin rights needed — it is your own folder."
        }
    }

    var body: some View {
        Form {
            Section {
                Picker("Hotkey", selection: $model.data.hotkey) {
                    Text("Fn / Globe").tag("fn")
                    Text("Right Option").tag("right_opt")
                    Text("Left Option").tag("left_opt")
                    Text("Right Command").tag("right_cmd")
                }
                if model.data.hotkey == "fn" && !model.data.fn_key_action.isEmpty {
                    LabeledContent {
                        Button("Keyboard Settings…") {
                            NSWorkspace.shared.open(URL(string: "x-apple.systempreferences:com.apple.Keyboard-Settings.extension")!)
                        }
                    } label: {
                        Label("macOS uses this key too", systemImage: "exclamationmark.triangle.fill")
                            .foregroundStyle(.orange)
                        Text("A press of Fn / Globe \(model.data.fn_key_action). Set \u{201C}Press 🌐 key to\u{201D} to Do Nothing, or pick another hotkey.")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                Picker("Mode", selection: $model.data.mode) {
                    Text("Toggle").tag("toggle")
                    Text("Push to talk").tag("ptt")
                }
                if model.data.mode == "toggle" {
                    Picker(selection: $model.data.tap_to_record) {
                        Text("Double-tap").tag("double")
                        Text("Single tap").tag("single")
                    } label: {
                        Text("Start and stop with")
                        Text("A tap only counts on its own: \(hotkeyName) held with another key does nothing")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Toggle(isOn: Binding(get: { model.data.hold_to_stream && streamTarget != "unavailable" },
                                         set: { model.data.hold_to_stream = $0 })) {
                        Text("Hold to stream live")
                        Text(streamTarget == "unavailable"
                             ? "Whisper can't stream — switch the on-device model to Parakeet, or the backend to auto or AssemblyAI"
                             : "Holding \(hotkeyName) streams \(streamTarget == "on-device" ? "on-device via Parakeet" : "via AssemblyAI"); off means only the \(tapWord.lowercased()) does anything")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    .disabled(streamTarget == "unavailable")
                }
                if model.data.mode == "ptt" || model.data.hold_to_stream {
                    Toggle(isOn: $model.data.stream_to_start_tab) {
                        Text("Stream into the start tab")
                        Text("In meum, live text keeps going to the tab you started in, even if you switch tabs while you speak. Off: it goes wherever focus is")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                }
                LabeledContent {
                    ShortcutRecorder(spec: $model.data.repaste_hotkey)
                } label: {
                    Text("Re-paste last")
                    Text("Pastes the most recent transcription again")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Toggle(isOn: $model.data.paste_to_origin_app) {
                    Text("Paste into the app I started in")
                    Text("Recordings go back to the app that was in front when you started")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Toggle(isOn: $model.data.return_focus_after_paste) {
                    Text("Return to where I was afterwards")
                    Text("Off keeps the original app in front after the paste")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .disabled(!model.data.paste_to_origin_app)
            } header: {
                Text("Dictation")
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    if model.data.mode == "ptt" {
                        Text("Hold \(hotkeyName) to stream live \(streamTarget == "on-device" ? "on-device" : "via AssemblyAI"); release to stop.")
                    } else if model.data.hold_to_stream {
                        Text("\(tapWord) \(hotkeyName) to start recording and again to stop and paste. Hold it to stream live \(streamTarget == "on-device" ? "on-device" : "via AssemblyAI"). While recording, Option and Return twice stops, pastes and presses Return.")
                    } else {
                        Text("\(tapWord) \(hotkeyName) to start recording and again to stop and paste. While recording, Option and Return twice stops, pastes and presses Return.")
                    }
                    Text("While you record, a glass pill shows your voice. Each small blob to its left is an earlier recording still being transcribed; texts arrive in the order you spoke them. In meum, the line above the pill (→ workspace · labels) names the tab the text will go to.")
                }
            }

            Section {
                Picker("Backend", selection: $model.data.backend) {
                    Text("On-device (MLX)").tag("mlx")
                    Text("AssemblyAI (cloud)").tag("assemblyai")
                    Text("Auto — by duration").tag("auto")
                }
                if model.data.backend == "auto" {
                    LabeledContent("Send to cloud above") {
                        HStack(spacing: 4) {
                            TextField(
                                "", value: $model.data.auto_threshold_sec,
                                format: .number.precision(.fractionLength(0))
                            )
                            .frame(width: 56)
                            .multilineTextAlignment(.trailing)
                            Stepper(
                                "", value: $model.data.auto_threshold_sec,
                                in: 5...3600, step: 5
                            )
                            .labelsHidden()
                            Text("seconds").foregroundStyle(.secondary)
                        }
                    }
                }
            } header: {
                Text("Transcription")
            } footer: {
                switch model.data.backend {
                case "mlx":
                    Text("Runs entirely on this Mac using the on-device model selected below.")
                case "assemblyai":
                    Text("Every recording is uploaded to AssemblyAI.")
                default:
                    Text("Short recordings stay on-device; longer ones are uploaded to AssemblyAI.")
                }
            }

            Section {
                Picker("Model", selection: $model.data.local_model) {
                    ForEach(model.data.local_models, id: \.key) { m in
                        Text(m.name).tag(m.key)
                    }
                }
                ForEach(model.data.local_models, id: \.key) { m in
                    let st = model.modelStatus[m.key] ?? ModelStatus()
                    LabeledContent {
                        switch st.state {
                        case "ready":
                            HStack(spacing: 10) {
                                Label("Ready", systemImage: "checkmark.circle.fill")
                                    .foregroundStyle(.green)
                                    .labelStyle(.titleAndIcon)
                                Button("Remove…") { confirmRemove(m, detail: st.detail) }
                            }
                        case "downloading":
                            HStack(spacing: 8) {
                                ProgressView(value: st.progress)
                                    .frame(width: 140)
                                Text(st.progress.formatted(.percent.precision(.fractionLength(0))))
                                    .monospacedDigit()
                                    .foregroundStyle(.secondary)
                                    .frame(width: 40, alignment: .trailing)
                            }
                        case "error":
                            Button("Retry Download") { model.onAction?("downloadModel:\(m.key)") }
                        default:
                            Button("Download…") { model.onAction?("downloadModel:\(m.key)") }
                        }
                    } label: {
                        Text(m.name)
                        Text(st.detail.isEmpty ? m.size : st.detail)
                            .font(.caption)
                            .foregroundStyle(st.state == "error" ? .red : .secondary)
                    }
                }
            } header: {
                Text("On-device model")
            } footer: {
                let blurb = model.data.local_models.first { $0.key == model.data.local_model }?.blurb ?? ""
                Text(blurb + (blurb.isEmpty ? "" : " ") + "Both detect the language you speak by themselves. Needed for the on-device and auto backends; downloaded once from Hugging Face into ~/.cache/huggingface. The AssemblyAI backend works without it.")
            }

            Section {
                SecureField("API key", text: $model.data.assemblyai_api_key)
                TextField(
                    "Language", text: $model.data.aai_language,
                    prompt: Text("auto-detect")
                )
                Picker("Region", selection: $model.data.aai_region) {
                    Text("EU").tag("eu")
                    Text("US").tag("us")
                }
                Toggle(isOn: Binding(get: { !model.data.aai_keep_remote },
                                     set: { model.data.aai_keep_remote = !$0 })) {
                    Text("Delete transcripts at AssemblyAI")
                    Text("Right after vlow has the text; the recording stays on this Mac")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } header: {
                Text("AssemblyAI")
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Needed for the cloud and auto backends, and for hold-to-stream unless you are streaming on-device with Parakeet. Language is an ISO 639-1 code such as de or en; leave it empty to auto-detect. EU keeps your audio and text inside the EU.")
                    Link("Get an API key…", destination: URL(string: "https://www.assemblyai.com/dashboard/api-keys")!)
                }
            }

            Section {
                ScrollViewReader { scroller in
                    List(selection: $selectedWord) {
                        ForEach($model.words) { $word in
                            TextField("Word or name", text: $word.text)
                                .textFieldStyle(.plain)
                                .focused($focusedWord, equals: word.id)
                                .id(word.id)
                        }
                    }
                    .frame(minHeight: 120, maxHeight: 160)
                    .alternatingRowBackgrounds()
                    // The new row lands below the list's visible part once it
                    // holds more than a few words: bring it into view and put
                    // the cursor in it, or the plus seems to do nothing.
                    .onChange(of: selectedWord) { _, id in
                        guard let id, model.words.first(where: { $0.id == id })?
                            .text.trimmingCharacters(in: .whitespaces).isEmpty == true else { return }
                        withAnimation { scroller.scrollTo(id, anchor: .bottom) }
                        DispatchQueue.main.async { focusedWord = id }
                    }
                }
                HStack(spacing: 0) {
                    Button {
                        if let empty = model.words.first(where: { $0.text.trimmingCharacters(in: .whitespaces).isEmpty }) {
                            selectedWord = empty.id  // one blank row at a time
                            return
                        }
                        let w = KnownWord(text: "")
                        model.words.append(w)
                        selectedWord = w.id
                    } label: {
                        Image(systemName: "plus").frame(width: 24, height: 20)
                    }
                    Divider().frame(height: 14)
                    Button {
                        if let id = selectedWord {
                            model.words.removeAll { $0.id == id }
                            selectedWord = nil
                        }
                    } label: {
                        Image(systemName: "minus").frame(width: 24, height: 20)
                    }
                    .disabled(selectedWord == nil)
                    Spacer()
                }
                .buttonStyle(.borderless)
            } header: {
                Text("Known words")
            } footer: {
                Text("Names and terms every backend is nudged toward. Applied from the next recording on.")
            }

            Section {
                LabeledContent {
                    Button("Check Now") { model.onAction?("checkUpdates") }
                        .disabled(model.updateProgress.visible)
                } label: {
                    Text("Version \(model.data.app_version)")
                    if !model.updateStatus.isEmpty {
                        Text(model.updateStatus).font(.caption).foregroundStyle(.secondary)
                    }
                }
                if model.updateProgress.visible {
                    HStack(spacing: 8) {
                        if let f = model.updateProgress.fraction {
                            ProgressView(value: f)
                            Text(f.formatted(.percent.precision(.fractionLength(0))))
                                .monospacedDigit()
                                .foregroundStyle(.secondary)
                                .frame(width: 40, alignment: .trailing)
                        } else {
                            ProgressView()
                                .progressViewStyle(.linear)
                        }
                    }
                }
                Toggle("Check for updates automatically", isOn: $model.data.check_updates)
                Toggle(isOn: $model.data.install_updates_when_idle) {
                    Text("Install updates when vlow is idle")
                    Text(model.data.last_auto_update.isEmpty
                         ? "No dialog: a found update is installed after 10 minutes without dictation, and vlow tells you afterwards what it installed."
                         : model.data.last_auto_update)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                .disabled(!model.data.check_updates)
            } header: {
                Text("Updates")
            } footer: {
                Text("Updates come from the vlow GitHub releases. Installing one checks its signature, replaces the app and relaunches it; if macOS asks for Accessibility again, grant it and relaunch vlow. A source checkout pulls, syncs and rebuilds instead.")
            }

            Section {
                Toggle(isOn: $model.data.start_at_login) {
                    Text("Start vlow at login")
                    Text("Also restarts vlow if it ever crashes, and keeps the logs in ~/Library/Logs/vlow")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } header: {
                Text("Startup")
            } footer: {
                Text("Takes effect at your next login. Quitting vlow from the menubar still quits it for the rest of the session.")
            }

            if model.data.cli_state != "unavailable" {
                Section {
                    LabeledContent("The `vlow` command") {
                        if model.data.cli_state == "ok" {
                            Text("Installed").foregroundStyle(.secondary)
                        } else {
                            Button(model.data.cli_state == "foreign" ? "Replace…" : "Install") {
                                model.onAction?("installCli")
                            }
                        }
                    }
                    if model.data.cli_state == "ok" && !model.data.cli_on_path {
                        Text(model.data.cli_path_line)
                            .font(.caption.monospaced())
                            .textSelection(.enabled)
                    }
                } header: {
                    Text("Command line")
                } footer: {
                    Text(cliFooter)
                        .font(.caption)
                        .textSelection(.enabled)
                }
            }

            Section {
                LabeledContent {
                    Button("Show in Finder") {
                        let dir = model.data.recordings_dir
                        try? FileManager.default.createDirectory(atPath: dir, withIntermediateDirectories: true)
                        NSWorkspace.shared.open(URL(fileURLWithPath: dir))
                    }
                } label: {
                    Text("Recordings")
                    Text("The last \(model.data.recordings_kept) recordings and their text stay on this Mac, so nothing is lost if a transcription fails")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                LabeledContent {
                    Button("Show in Finder") {
                        NSWorkspace.shared.selectFile(model.data.config_path, inFileViewerRootedAtPath: "")
                    }
                } label: {
                    Text("Config file")
                    Text(model.data.config_path)
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)
                        .textSelection(.enabled)
                }
                Toggle(isOn: Binding(get: { !model.data.board.isEmpty },
                                     set: { model.data.board = $0 ? model.data.board_default : "" })) {
                    Text("Show a board in vinea")
                    if !model.data.board_unavailable.isEmpty && model.data.board.isEmpty {
                        Text(model.data.board_unavailable)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else if model.data.board.isEmpty {
                        Text("\u{201C}\(model.data.board_question)\u{201D} answered on the board \(model.data.board_default): setup, the last dictations and what failed. Lengths and outcomes only, never your text")
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    } else {
                        HStack(spacing: 4) {
                            Text("\(model.data.board), updated every 5 minutes and after each dictation.")
                            Link("Open", destination: URL(string: "vinea://board/\(model.data.board)")!)
                        }
                        .font(.caption)
                        .foregroundStyle(.secondary)
                    }
                }
                .disabled(!model.data.board_unavailable.isEmpty && model.data.board.isEmpty)
                LabeledContent {
                    Button("Uninstall…") { model.onAction?("uninstall") }
                } label: {
                    Text("Uninstall vlow")
                    Text("Stops it starting at login and removes the `vlow` command; asks before deleting models and recordings")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            } header: {
                Text("On this Mac")
            }
        }
        .formStyle(.grouped)
        .frame(width: 520)
    }
}

@objc(VlowSettings)
public final class VlowSettings: NSObject {
    private static var window: NSWindow?
    private static let model = VlowSettingsModel()
    /// The app that was in front before Settings took over; it gets focus
    /// back when the window closes (vlow has no other windows, so macOS
    /// would otherwise leave vlow active with nothing to type into).
    private static var previousApp: NSRunningApplication?

    /// Show (or bring forward) the settings window. `json` is the current
    /// configuration; each change is delivered as JSON to
    /// `[target performSelector:selector withObject:json]` on the main thread,
    /// button presses (e.g. "downloadModel") to `actionSelector` as a string.
    @MainActor
    @objc(show:target:selector:actionSelector:)
    public static func show(_ json: String, target: NSObject, selector: String, actionSelector: String) {
        model.load(json: json)
        let sel = NSSelectorFromString(selector)
        let actionSel = NSSelectorFromString(actionSelector)
        model.onChange = { [weak target] out in
            _ = target?.perform(sel, with: out as NSString)
        }
        model.onAction = { [weak target] name in
            _ = target?.perform(actionSel, with: name as NSString)
        }
        if let front = NSWorkspace.shared.frontmostApplication,
           front.processIdentifier != ProcessInfo.processInfo.processIdentifier {
            previousApp = front
        }
        if window == nil {
            let host = NSHostingController(rootView: SettingsView(model: model))
            let w = NSWindow(contentViewController: host)
            w.title = "vlow Settings"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable]
            w.isReleasedWhenClosed = false
            w.contentMinSize = NSSize(width: 520, height: 480)
            w.contentMaxSize = NSSize(width: 520, height: 2000)
            let screenH = NSScreen.main?.visibleFrame.height ?? 900
            w.setContentSize(NSSize(width: 520, height: min(860, screenH - 60)))
            w.center()
            NotificationCenter.default.addObserver(
                forName: NSWindow.willCloseNotification, object: w, queue: .main
            ) { _ in
                let me = ProcessInfo.processInfo.processIdentifier
                guard NSWorkspace.shared.frontmostApplication?.processIdentifier == me,
                      let prev = previousApp, !prev.isTerminated else { return }
                prev.activate(options: [.activateIgnoringOtherApps])
            }
            window = w
        }
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
    }

    @MainActor
    @objc(setUpdateStatus:)
    public static func setUpdateStatus(_ text: String) {
        model.updateStatus = text
    }

    /// Progress bar under the Updates row: {"visible": bool, "fraction": 0…1 | null}.
    @MainActor
    @objc(setUpdateProgress:)
    public static func setUpdateProgress(_ json: String) {
        guard let raw = json.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(UpdateProgress.self, from: raw)
        else { return }
        model.updateProgress = parsed
    }

    /// Update one on-device model row: {"model","state","progress","detail"}.
    @MainActor
    @objc(setModelStatus:)
    public static func setModelStatus(_ json: String) {
        guard let raw = json.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(ModelStatus.self, from: raw)
        else { return }
        model.modelStatus[parsed.model] = parsed
    }

    /// Replace the window's contents (e.g. after config.toml changed on disk).
    @MainActor
    @objc(update:)
    public static func update(_ json: String) {
        model.load(json: json)
    }

    @MainActor
    @objc public static func isVisible() -> Bool {
        window?.isVisible ?? false
    }

    /// Test hooks for the shortcut recorder: build the pynput spec the way a
    /// key event would, and render a spec the way the button shows it.
    /// Returns "" when the combination is not usable as a shortcut.
    @objc(shortcutSpecForKeyCode:flags:characters:)
    public static func shortcutSpec(forKeyCode keyCode: UInt16, flags: UInt, characters: String) -> String {
        ShortcutRecorder.parse(keyCode: keyCode, flags: NSEvent.ModifierFlags(rawValue: flags), characters: characters) ?? ""
    }

    @objc(shortcutDisplay:)
    public static func shortcutDisplay(_ spec: String) -> String {
        ShortcutRecorder.display(spec)
    }

    /// Test hook: apply `json` as if the user had edited the form, so the
    /// debounced change callback fires without UI interaction.
    @MainActor
    @objc(simulateEdit:)
    public static func simulateEdit(_ json: String) {
        guard let raw = json.data(using: .utf8),
              let parsed = try? JSONDecoder().decode(SettingsData.self, from: raw)
        else { return }
        model.data = parsed
        model.words = parsed.known_words.map { KnownWord(text: $0) }
    }
}
