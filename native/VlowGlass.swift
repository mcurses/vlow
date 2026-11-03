// Liquid-glass overlay pill rendered with SwiftUI's native glass APIs.
//
// Compiled to dist/libVlowGlass.dylib by scripts/build-glass.sh and loaded
// from Python (vlow/overlay.py) via dlopen + the ObjC runtime. The Python
// side owns the NSPanel (position, Spaces behavior, drag); this module owns
// everything drawn inside it, including the materialize/dematerialize
// "blub" transitions that AppKit's NSGlassEffectView cannot do.

import AppKit
import SwiftUI

private let barCount = 28
private let pillSize = CGSize(width: 200, height: 52)
// Queued transcriptions bud out of the pill's left edge as glass circles.
// blobGap is small enough that GlassEffectContainer merges neighbours into
// one liquid shape and lets them separate again as they resolve.
private let blobSize = 40.0
private let blobGap = 10.0
// How far apart shapes still fuse into one liquid body. Larger than the
// layout gap on purpose: that is what grows the metaball neck between
// neighbouring blobs and between the newest blob and the pill.
private let blobMergeSpacing = 34.0
private let blobBars = 5
// Slack around the pill for the materialize wobble.
private let pillMargin = CGSize(width: 32, height: 16)
// The target caption above the pill ("→ Shop · reviewer") and its distance to it.
private let captionHeight = 22.0
private let captionGap = 6.0
// Rate at which Python pushes mic levels (one bar shift each); mirrors
// LEVEL_PUSH_INTERVAL_SEC in vlow/app.py so the outgoing snapshot keeps
// scrolling at the same speed as the live bars.
private let levelPushHz = 29.0

@objc(VlowGlassModel)
public final class VlowGlassModel: NSObject, ObservableObject {
    // "hidden" | "record" | "busy" — main thread only.
    @Published var mode: String = "hidden"
    var previousMode: String = "hidden"
    var modeChangedAt: TimeInterval = 0
    var levels: [Double] = Array(repeating: 0, count: barCount)
    /// One entry per in-flight transcription, oldest first. The pill sits to
    /// the right of them, so a new job buds off the pill and pushes the
    /// older ones further left.
    @Published var jobs: [String] = []
    /// Who the recording is for (a session name), shown above the pill while
    /// recording. Empty: no caption.
    @Published var target: String = ""

    var showsCaption: Bool { mode == "record" && !target.isEmpty }

    @objc public func setTarget(_ name: String) {
        guard name != target else { return }
        withAnimation(.easeOut(duration: 0.2)) {
            self.target = name
        }
    }

    @objc public func setJobs(_ ids: [String]) {
        guard ids != jobs else { return }
        withAnimation(.spring(response: 0.46, dampingFraction: 0.72)) {
            self.jobs = ids
        }
    }

    @objc public func setMode(_ mode: String) {
        previousMode = self.mode
        modeChangedAt = Date().timeIntervalSinceReferenceDate
        withAnimation(.spring(response: 0.42, dampingFraction: 0.74)) {
            self.mode = mode
        }
        if mode == "record" {
            levels = Array(repeating: 0, count: barCount)
        }
    }

    @objc public func pushLevel(_ value: Double) {
        levels.removeFirst()
        // Blend with the neighbor so the scroll reads as one waveform.
        levels.append(max(min(1, max(0, value)), (levels.last ?? 0) * 0.72))
    }
}

private struct BarsView: View {
    @ObservedObject var model: VlowGlassModel

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 40.0)) { context in
            Canvas { g, size in
                let t = context.date.timeIntervalSinceReferenceDate
                let gap = 2.5
                let barW = (size.width - gap * Double(barCount - 1)) / Double(barCount)
                g.addFilter(.shadow(color: .black.opacity(0.7), radius: 4, y: 0.5))
                let elapsed = t - model.modeChangedAt
                // Wave phase is the integral of the smootherstep ramp, so the
                // wave starts stationary and accelerates C²-smoothly to full
                // speed instead of popping in at 7 rad/s.
                // ∫₀ᵖ (6u⁵−15u⁴+10u³) du = p⁶ − 3p⁵ + 2.5p⁴  (= 0.5 at p = 1)
                let rampT = 0.45
                let rp = min(1.0, max(0.0, elapsed / rampT))
                let rampIntegral = rp * rp * rp * rp * (2.5 + rp * (rp - 3.0))
                let phase = 7.0 * (rampT * rampIntegral + max(0.0, elapsed - rampT))
                // The outgoing recording snapshot keeps scrolling out to the
                // left (index shift at the live push cadence) so bar motion
                // never freezes while the wave sweeps in.
                let scrollShift = Int(elapsed * levelPushHz)
                func source(_ mode: String, _ i: Int, scrolled: Bool) -> Double {
                    switch mode {
                    case "busy": return 0.30 + 0.24 * sin(phase + Double(i) * 0.48)
                    case "record":
                        let j = scrolled ? i + scrollShift : i
                        return j < barCount ? model.levels[j] : 0
                    default: return 0
                    }
                }
                // Per-bar stagger sweeps the morph left→right; smootherstep
                // (Perlin quintic) is C² — curvature eases in and out of the
                // transition with no jerk at either end.
                for i in 0..<barCount {
                    let p = min(1.0, max(0.0, (elapsed - Double(i) * 0.012) / 0.45))
                    let blend = p * p * p * (p * (p * 6 - 15) + 10)
                    let level = source(model.previousMode, i, scrolled: model.previousMode == "record") * (1 - blend)
                        + source(model.mode, i, scrolled: false) * blend
                    let edge = min(1.0, Double(i + 1) / 4.0, Double(barCount - i) / 4.0)
                    let f = Double(i) / Double(barCount - 1)
                    let color = Color(
                        red: 0.48 + (0.12 - 0.48) * f,
                        green: 0.30 + (0.78 - 0.30) * f,
                        blue: 0.98
                    ).opacity(edge)
                    let h = max(barW, level * size.height)
                    let rect = CGRect(
                        x: Double(i) * (barW + gap),
                        y: (size.height - h) / 2,
                        width: barW,
                        height: h
                    )
                    g.fill(Path(roundedRect: rect, cornerRadius: barW / 2), with: .color(color))
                }
            }
        }
        .frame(width: 156, height: 28)
    }
}

/// One queued transcription: a glass circle with a miniature version of the
/// pill's busy wave running inside it. Each blob is phase-offset by its id so
/// a row of them ripples instead of pulsing in lockstep.
private struct BlobView: View {
    let id: String

    private var phaseOffset: Double {
        // Stable per-job offset; abs() because hashValue can be negative.
        Double(abs(id.hashValue) % 1000) / 1000.0 * 2 * .pi
    }

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 40.0)) { context in
            Canvas { g, size in
                let t = context.date.timeIntervalSinceReferenceDate
                let phase = 7.0 * t + phaseOffset
                let gap = 2.5
                let barW = (size.width - gap * Double(blobBars - 1)) / Double(blobBars)
                g.addFilter(.shadow(color: .black.opacity(0.7), radius: 3, y: 0.5))
                for i in 0..<blobBars {
                    let level = 0.34 + 0.30 * sin(phase + Double(i) * 0.72)
                    // Round the row off to the circle so the outer bars stay
                    // inside the glass edge.
                    let f = (Double(i) - Double(blobBars - 1) / 2) / (Double(blobBars) / 2)
                    let envelope = sqrt(max(0, 1 - f * f * 0.82))
                    let h = max(barW, level * size.height * envelope)
                    let c = Double(i) / Double(blobBars - 1)
                    let color = Color(
                        red: 0.48 + (0.12 - 0.48) * c,
                        green: 0.30 + (0.78 - 0.30) * c,
                        blue: 0.98
                    )
                    let rect = CGRect(
                        x: Double(i) * (barW + gap),
                        y: (size.height - h) / 2,
                        width: barW,
                        height: h
                    )
                    g.fill(Path(roundedRect: rect, cornerRadius: barW / 2), with: .color(color))
                }
            }
        }
        .frame(width: blobSize * 0.52, height: blobSize * 0.46)
        .frame(width: blobSize, height: blobSize)
    }
}

private struct PillView: View {
    @ObservedObject var model: VlowGlassModel

    /// Ties the blobs and the pill into one morphing glass system, so a new
    /// blob separates out of the pill rather than fading in on top of it.
    @Namespace private var glassNS

    var body: some View {
        VStack(alignment: .trailing, spacing: captionGap) {
            if model.showsCaption {
                CaptionView(text: "→ " + model.target)
                    .frame(width: pillSize.width)  // centred over the pill
                    .transition(.opacity.combined(with: .offset(y: 6)))
            }
            glass
        }
        .frame(
            width: PillView.width(jobCount: model.jobs.count, pillVisible: model.mode != "hidden"),
            height: PillView.height(caption: model.showsCaption),
            alignment: .bottomTrailing
        )
    }

    private var glass: some View {
        GlassEffectContainer(spacing: blobMergeSpacing) {
            HStack(spacing: blobGap) {
                ForEach(model.jobs, id: \.self) { id in
                    BlobView(id: id)
                        .glassEffect(.clear, in: .circle)
                        .glassEffectID(id, in: glassNS)
                        .glassEffectTransition(.matchedGeometry)
                }
                if model.mode != "hidden" {
                    BarsView(model: model)
                        .frame(width: pillSize.width, height: pillSize.height)
                        .glassEffect(.clear, in: .capsule)
                        .glassEffectID("pill", in: glassNS)
                        .glassEffectTransition(.materialize)
                }
            }
        }
        // Trailing: the pill keeps its place on screen while blobs grow to
        // the left (overlay.py pins the panel's right edge to match).
        .frame(
            width: PillView.width(jobCount: model.jobs.count, pillVisible: model.mode != "hidden"),
            height: pillSize.height + pillMargin.height,
            alignment: .trailing
        )
    }

    static func height(caption: Bool) -> Double {
        pillSize.height + pillMargin.height + (caption ? captionHeight + captionGap : 0)
    }

    /// The pill only claims width while it is on screen, so a panel holding
    /// nothing but blobs has no dead area hanging off its left.
    static func width(jobCount: Int, pillVisible: Bool) -> Double {
        let pill = pillVisible ? pillSize.width : 0
        return pill + pillMargin.width + Double(jobCount) * (blobSize + blobGap)
    }
}

/// One line over the pill naming where the dictation goes. Its own small
/// glass capsule, outside the pill's container so it never fuses with it.
private struct CaptionView: View {
    let text: String

    var body: some View {
        Text(text)
            .font(.system(size: 12, weight: .semibold))
            .foregroundStyle(.white)
            .shadow(color: .black.opacity(0.7), radius: 3, y: 0.5)
            .lineLimit(1)
            .truncationMode(.middle)
            .padding(.horizontal, 10)
            .frame(height: captionHeight)
            .glassEffect(.clear, in: .capsule)
            .frame(maxWidth: pillSize.width)
    }
}

private final class DraggableHostingView<Content: View>: NSHostingView<Content> {
    override var mouseDownCanMoveWindow: Bool { true }

    @MainActor required init(rootView: Content) {
        super.init(rootView: rootView)
    }

    @MainActor required init?(coder: NSCoder) {
        fatalError("not supported")
    }
}

@objc(VlowGlass)
public final class VlowGlass: NSObject {
    @objc public static func makeModel() -> VlowGlassModel {
        VlowGlassModel()
    }

    /// Returns a hosting view sized (pill + blub margin); background drags
    /// still move the window. Call from the main thread.
    @MainActor
    @objc public static func makeView(_ model: VlowGlassModel) -> NSView {
        let host = DraggableHostingView(rootView: PillView(model: model))
        host.frame = NSRect(
            x: 0, y: 0,
            width: PillView.width(jobCount: 0, pillVisible: true),
            height: pillSize.height + pillMargin.height
        )
        return host
    }

    /// Panel width for a given number of in-flight jobs. Swift owns the
    /// geometry; overlay.py asks rather than duplicating the arithmetic.
    @objc(viewWidthForJobCount:pillVisible:)
    public static func viewWidth(forJobCount n: Int, pillVisible: Bool) -> Double {
        PillView.width(jobCount: n, pillVisible: pillVisible)
    }

    /// Panel height with or without the target caption.
    @objc(viewHeightWithCaption:)
    public static func viewHeight(withCaption caption: Bool) -> Double {
        PillView.height(caption: caption)
    }
}
