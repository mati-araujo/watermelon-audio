// ===========================================================================
// REQ-065 S1 — el render: una lectura del ring por bloque, todo bloque pasa por el looper y el
// transport una vez, el volumen de monitoreo es un fader en el hilo de salida y el camino directo
// (entrada por callback: USB / iOS) pasa por el DSP de entrada.
//
// DE DONDE SALEN ESTOS TESTS
// --------------------------
// De los criterios de aceptación de la etapa (specs/REQ-065, S1), escritos ANTES de la
// implementación. Cada test lleva el literal `AC-065.k.x` encima y una línea `Atrapa:` con el bug
// plausible que lo vuelve rojo. No espejan el código: se maneja el motor por su superficie pública
// (`renderBlock(out, in, n)`, los setters de monitoreo, el `InputNode`) y se mide AUDIO.
//
// LOS DOS CAMINOS DE ENTRADA
// --------------------------
//   - "Oboe":    un hilo de captura llama `InputNode::processInputBlock` (con
//                `gInputNodeForceStreamRunning`, que es la única forma de que corra en host) y el
//                motor lee el ring de monitoreo: `renderBlock(out, nullptr, n)`.
//   - "Callback": el backend entrega la entrada en el mismo callback (USB / iOS):
//                `renderBlock(out, in, n)`.
//
// LA MEDIDA DE NIVEL (skill `medir-dsp` — no existe en ~/.claude/skills de esta máquina; se aplica
// su criterio tal como lo pidió el líder)
// ---------------------------------------------------------------------------------------------
// Δ dB contra la referencia DEL MISMO TEST, nunca contra una constante adivinada: cada medida
// renderiza la misma escena dos veces cambiando UNA sola cosa (volumen, ganancia) y compara los dos
// RMS en régimen (salteando los primeros bloques, donde corre la rampa del fader). Lo único fijo
// es el número del criterio (−3,1 dB = 20·log10(0,7); +6 dB), que es el contrato.
//
// SINCRONIZACIÓN (REQ-002)
// ------------------------
// Ningún test espera una duración y afirma después. El único test de dos hilos se acompasa por
// contadores de bloque (atómicos), con un techo sólo para no colgarse si el otro lado murió.
// ===========================================================================
#include "../AudioEngine.h"
#include "../../nodes/InputNode.h"

#include <gtest/gtest.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <memory>
#include <string>
#include <thread>
#include <vector>

// Definido en nodes/InputNode.cpp bajo WMA_TEST_HOOKS (el CMake de este directorio lo activa).
extern std::atomic<bool> gInputNodeForceStreamRunning;

namespace {

constexpr int kRate = 48000;
constexpr int kBlock = 192;            // frames por bloque de salida
constexpr int kMaxBlock = 512;
constexpr int kTrackFrames = kBlock * 64;   // 12288: un número entero de ciclos de kTrackHz
constexpr double kTrackHz = 390.625;        // 100 ciclos exactos en kTrackFrames a 48 kHz
constexpr float kTrackAmp = 0.3f;
constexpr double kToneHz = 1013.0;     // no potencia de dos, no múltiplo del bloque
constexpr double kCaptureHz = 6011.0;  // lo que entrega el stream propio forzado (D33): jamás debe sonar
constexpr double kPi = 3.14159265358979323846;
constexpr int kTrack = 0;

/// Piso de "esto de verdad suena": el silencio del motor mide ~1e-5 (ver test_fx_track_routing).
constexpr double kAudible = 0.01;

// ---------------------------------------------------------------------------
// Utilidades
// ---------------------------------------------------------------------------

double rmsOf(const float* v, size_t n) {
    if (n == 0) return 0.0;
    double sum = 0.0;
    for (size_t i = 0; i < n; ++i) sum += static_cast<double>(v[i]) * v[i];
    return std::sqrt(sum / static_cast<double>(n));
}

double rmsOf(const std::vector<float>& v) { return rmsOf(v.data(), v.size()); }

double dB(double num, double den) { return 20.0 * std::log10(num / den); }

/// Amplitud de la componente de `hz` en el canal izquierdo de `stereo` (Goertzel).
double toneAmplitude(const float* stereo, int frames, double hz) {
    const double w = 2.0 * kPi * hz / kRate;
    const double coeff = 2.0 * std::cos(w);
    double s1 = 0.0, s2 = 0.0;
    for (int i = 0; i < frames; ++i) {
        const double s0 = static_cast<double>(stereo[static_cast<size_t>(i) * 2]) + coeff * s1 - s2;
        s2 = s1;
        s1 = s0;
    }
    const double power = s1 * s1 + s2 * s2 - coeff * s1 * s2;
    return 2.0 * std::sqrt(std::max(0.0, power)) / frames;
}

bool bitIdentical(const std::vector<float>& a, const std::vector<float>& b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        if (a[i] != b[i]) return false;
    }
    return true;
}

/// Espera por condición con techo, sin dormir. El techo no es un presupuesto: es el punto donde se
/// deja de esperar para poder FALLAR con mensaje en vez de colgar la suite (el otro hilo murió).
template <typename Pred>
bool spinUntil(Pred pred, std::chrono::seconds ceiling = std::chrono::seconds(20)) {
    const auto deadline = std::chrono::steady_clock::now() + ceiling;
    while (!pred()) {
        if (std::chrono::steady_clock::now() >= deadline) return false;
        std::this_thread::yield();
    }
    return true;
}

/// Seno continuo entre bloques, estéreo (los dos canales iguales).
class ToneSource {
public:
    explicit ToneSource(double hz = kToneHz, float amp = 0.2f) : mHz(hz), mAmp(amp) {}

    void setAmp(float amp) { mAmp = amp; }
    void setHz(double hz) { mHz = hz; mPhase = 0.0; }

    void fill(std::vector<float>& stereo, int frames) {
        stereo.assign(static_cast<size_t>(frames) * 2, 0.0f);
        if (mAmp == 0.0f) return;   // entrada muda: ceros exactos
        for (int i = 0; i < frames; ++i) {
            const float v = static_cast<float>(mAmp * std::sin(mPhase));
            mPhase += 2.0 * kPi * mHz / kRate;
            if (mPhase >= 2.0 * kPi) mPhase -= 2.0 * kPi;
            stereo[static_cast<size_t>(i) * 2] = v;
            stereo[static_cast<size_t>(i) * 2 + 1] = v;
        }
    }

private:
    double mHz;
    float mAmp;
    double mPhase = 0.0;
};

enum class Mode { ChaosPad, Mix, InputFx };
enum class Delivery { None, Callback, Oboe };

const char* name(Mode m) {
    switch (m) {
        case Mode::ChaosPad: return "CHAOS_PAD";
        case Mode::Mix: return "MIX";
        case Mode::InputFx: return "INPUT_FX";
    }
    return "?";
}

const char* name(Delivery d) {
    switch (d) {
        case Delivery::None: return "sin entrada";
        case Delivery::Callback: return "entrada por callback";
        case Delivery::Oboe: return "entrada por Oboe (processInputBlock)";
    }
    return "?";
}

/// El motor offline con un `InputNode` real enganchado, listo para manejar por `renderBlock`.
/// El modo no existe como estado del motor: lo definen el oscilador (habilitado o no) y el flag de
/// monitoreo del nodo, igual que `wma_set_audio_mode`.
class Rig {
public:
    Rig() {
        EXPECT_TRUE(engine.startOffline(kRate, kMaxBlock));
        node = std::make_shared<InputNode>();
        node->prepare(kRate, 4096);
        node->setInputGain(0.0f);            // el default es +12 dB: los tests lo fijan a propósito
        node->setMonitoringVolume(1.0f);
        engine.setInputNode(node);
        engine.setMasterVolume(1.0f);
        engine.setFrequencyAndAmplitude(440.0f, 0.0f);
    }

    ~Rig() {
        stopOwnStream();
        gInputNodeForceStreamRunning.store(false, std::memory_order_release);
        engine.setInputNode(nullptr);
        engine.stop();
    }

    Rig(const Rig&) = delete;
    Rig& operator=(const Rig&) = delete;

    void setScene(Mode mode, bool monitoring, bool instrumentOn) {
        engine.setOscillatorEnabled(mode != Mode::InputFx);
        node->setMonitoringEnabled(monitoring);
        engine.setFrequencyAndAmplitude(440.0f, instrumentOn ? 0.2f : 0.0f);
    }

    /// Graba un seno en `kTrack` y lo deja sonando en loop (por `looper.process`, como el resto de
    /// la suite): el cabezal arranca en 0 y avanza sólo cuando el motor mezcla la pista.
    void recordTrack() {
        AudioLooper& looper = engine.getAudioLooper();
        looper.setEnabled(true);
        ASSERT_TRUE(looper.prepareTrack(kTrack, kTrackFrames, kRate));
        looper.startRecording(kTrack);
        std::vector<float> buf(static_cast<size_t>(kBlock) * 2);
        int64_t playFrame = 0;
        for (int done = 0; done < kTrackFrames; done += kBlock) {
            for (int i = 0; i < kBlock; ++i) {
                const double n = static_cast<double>(done + i);
                const float v = static_cast<float>(kTrackAmp * std::sin(2.0 * kPi * kTrackHz * n / kRate));
                buf[static_cast<size_t>(i) * 2] = v;
                buf[static_cast<size_t>(i) * 2 + 1] = v;
            }
            looper.process(buf.data(), kBlock, playFrame);
            playFrame += kBlock;
        }
        looper.stopRecording();
    }

    /// Cabezal de la pista en frames (el looper lo expone como progreso 0..1).
    int trackHead() const {
        const AudioLooper& looper = engine.getAudioLooper();
        return static_cast<int>(std::lround(static_cast<double>(looper.getTrackProgress(kTrack))
                                            * looper.getTrackLengthFrames(kTrack)));
    }

    int64_t playFrame() const { return engine.getTransport().getPlayFrame(); }

    /// REQ-065 D33 — el stream propio del nodo corre (Android con LIBUSB y `wma_input_start`): un
    /// hilo de captura entrega un tono DISTINTO (`kCaptureHz`) por `processInputBlock`, acompasado
    /// con `step` por contadores de bloque (REQ-002). Arranca recién en el segundo `step`: el primero
    /// publica que la entrada es externa, y un bloque de captura anterior a eso no sería D33 sino
    /// la carrera de arranque, que cubre el test de transición.
    void startOwnStream() {
        if (mOwnStream.joinable()) return;
        mOwnStreamStop.store(false, std::memory_order_release);
        gInputNodeForceStreamRunning.store(true, std::memory_order_release);
        mOwnStream = std::thread([this] {
            ToneSource mic(kCaptureHz, 0.2f);
            std::vector<float> buf;
            for (int b = 1;; ++b) {
                if (!spinUntil([&] { return mOwnStreamGo.load(std::memory_order_acquire) >= b
                                            || mOwnStreamStop.load(std::memory_order_acquire); })
                    || mOwnStreamStop.load(std::memory_order_acquire)) {
                    return;
                }
                mic.fill(buf, kBlock);
                node->processInputBlock(buf.data(), kBlock, 2, InputNode::kCaptureXRunsUnknown);
                mOwnStreamDone.store(b, std::memory_order_release);
            }
        });
    }

    void stopOwnStream() {
        if (!mOwnStream.joinable()) return;
        mOwnStreamStop.store(true, std::memory_order_release);
        mOwnStream.join();
    }

    /// Un bloque de salida entregado por el camino pedido. Devuelve lo que devolvió `renderBlock`.
    bool step(Delivery d, ToneSource& src, std::vector<float>& out) {
        // El stream propio del nodo "corre" cuando la entrada llega por Oboe, o cuando
        // `startOwnStream` lo fuerza (D33).
        const bool ownStream = mOwnStream.joinable();
        gInputNodeForceStreamRunning.store(d == Delivery::Oboe || ownStream,
                                           std::memory_order_release);
        out.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
        const bool ok = stepBlock(d, src, out);
        if (ownStream && mSteps > 1) {
            // El bloque de captura del paso `mSteps` corrió en paralelo con el render: se espera
            // su fin antes del próximo paso.
            if (!spinUntil([&] { return mOwnStreamDone.load(std::memory_order_acquire) >= mSteps - 1; })) {
                ADD_FAILURE() << "el hilo de captura dejó de entregar";
            }
        }
        return ok;
    }

private:
    bool stepBlock(Delivery d, ToneSource& src, std::vector<float>& out) {
        ++mSteps;
        if (mOwnStream.joinable() && mSteps > 1) {
            mOwnStreamGo.store(mSteps - 1, std::memory_order_release);
        }
        switch (d) {
            case Delivery::None:
                return engine.renderBlock(out.data(), nullptr, kBlock);
            case Delivery::Callback:
                src.fill(in, kBlock);
                return engine.renderBlock(out.data(), in.data(), kBlock);
            case Delivery::Oboe:
                src.fill(in, kBlock);
                node->processInputBlock(in.data(), kBlock, 2, InputNode::kCaptureXRunsUnknown);
                return engine.renderBlock(out.data(), nullptr, kBlock);
        }
        return false;
    }

public:
    AudioEngine engine;
    std::shared_ptr<InputNode> node;
    std::vector<float> in;

private:
    std::thread mOwnStream;
    std::atomic<int> mOwnStreamGo{0};
    std::atomic<int> mOwnStreamDone{0};
    std::atomic<bool> mOwnStreamStop{false};
    int mSteps = 0;
};

}  // namespace

// ===========================================================================
// AC-065.2.1 — el looper y el transport corren exactamente UNA vez por bloque
// ===========================================================================

namespace {

/// Las 12 combinaciones modo × monitoreo × instrumento, con la entrega pedida. En cada una, durante
/// 6 bloques: el play frame avanza EXACTAMENTE `kBlock`, el cabezal de la pista del looper avanza
/// EXACTAMENTE `kBlock` (módulo su largo) y la pista suena.
void expectLooperAndTransportOncePerBlock(Delivery delivery) {
    // UN motor para las 12 combinaciones (armar un motor cuesta ~1 s a -O1 y bajo TSan mucho más):
    // entre combinaciones sólo cambian el oscilador, el monitoreo y la amplitud del instrumento, y 2
    // bloques de calentamiento absorben cualquier arrastre (el cabezal se mide por diferencia).
    Rig rig;
    rig.recordTrack();
    ToneSource src;
    std::vector<float> out;
    for (Mode mode : {Mode::ChaosPad, Mode::Mix, Mode::InputFx}) {
        for (bool monitoring : {true, false}) {
            for (bool instrument : {true, false}) {
                SCOPED_TRACE(std::string(name(mode)) + ", monitoreo "
                             + (monitoring ? "on" : "off") + ", instrumento "
                             + (instrument ? "on" : "off") + ", " + name(delivery));
                rig.setScene(mode, monitoring, instrument);

                for (int warm = 0; warm < 2; ++warm) {
                    ASSERT_TRUE(rig.step(delivery, src, out));
                }
                int badTransport = 0, badHead = 0, mute = 0;
                int firstBad = -1;
                for (int b = 0; b < 6; ++b) {
                    const int64_t frameBefore = rig.playFrame();
                    const int headBefore = rig.trackHead();
                    ASSERT_TRUE(rig.step(delivery, src, out));

                    // 0 = el bloque salió sin pasar por el looper/transport; 2x = pasó dos veces.
                    const bool t = rig.playFrame() - frameBefore != kBlock;
                    const bool h = (rig.trackHead() - headBefore + kTrackFrames) % kTrackFrames != kBlock;
                    const bool m = rmsOf(out) <= kAudible;
                    badTransport += t;
                    badHead += h;
                    mute += m;
                    if ((t || h || m) && firstBad < 0) firstBad = b;
                }
                EXPECT_EQ(badTransport, 0)
                    << "bloques en que el play frame NO avanzó exactamente un bloque (el primero: "
                    << firstBad << ")";
                EXPECT_EQ(badHead, 0)
                    << "bloques en que el cabezal de la pista NO avanzó exactamente un bloque "
                       "(looper congelado, o pista mezclada dos veces)";
                EXPECT_EQ(mute, 0) << "bloques mudos con una pista sonando";
                EXPECT_GT(rig.engine.getAudioLooper().getTrackPeakLevel(kTrack), 0.05f)
                    << "la pista del looper no sonó en ningún bloque";
            }
        }
    }
}

}  // namespace

// AC-065.2.1 — sin entrada (`renderBlock(out, nullptr, n)`): incluye el bloque «sin datos de
// entrada» de INPUT_FX con monitoreo encendido (el ring vacío) y el oscilador apagado con el
// monitoreo apagado (INPUT_FX × monitoreo off).
// Atrapa: `renderSingleTouch` con el oscilador apagado / `renderInputFx` sin datos que llenan ceros
// y salen sin pasar por `applyEffectsAndLooper` (D5/D27): el looper no suena y el transport se congela.
TEST(InputBusRender, AC_065_2_1_LooperAndTransportOncePerBlockWithoutInput) {
    expectLooperAndTransportOncePerBlock(Delivery::None);
}

// AC-065.2.1 — con entrada por callback (`renderBlock(out, in, n)`), el camino directo de USB/iOS.
// Atrapa: el camino directo con su propia copia del looper/transport (duplicado, una vez de más o de
// menos), o `INPUT_FX` con monitoreo apagado que se lleva el looper puesto.
TEST(InputBusRender, AC_065_2_1_LooperAndTransportOncePerBlockWithCallbackInput) {
    expectLooperAndTransportOncePerBlock(Delivery::Callback);
}

// AC-065.2.1 — con entrada por Oboe (el ring lo escribe `processInputBlock`).
// Atrapa: el segundo lector del ring en INPUT_FX (D6) que deja el bloque mudo y sin looper.
TEST(InputBusRender, AC_065_2_1_LooperAndTransportOncePerBlockWithOboeInput) {
    expectLooperAndTransportOncePerBlock(Delivery::Oboe);
}

// AC-065.2.1 — «un bloque sin datos de entrada» en el camino de Oboe: la captura entrega un bloque de
// cada tres, así que dos de cada tres bloques de salida encuentran el ring vacío (INPUT_FX, monitoreo
// encendido). El looper y el transport tienen que avanzar igual en TODOS.
// Atrapa: `renderInputFx` con `framesRead == 0` que sale sin tick (el transport se congela justo
// cuando el micrófono se atrasa, que es cuando más se nota).
TEST(InputBusRender, AC_065_2_1_LooperAndTransportAdvanceWhenTheRingRunsDry) {
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    rig.recordTrack();
    ToneSource src;
    std::vector<float> out;
    std::vector<float> chunk;

    // Los dos primeros bloques son el arranque de la pista (su mezclador sube desde cero): no se miden.
    // Bloque b feed si b % 3 == 0: 0..2 de calentamiento + 9 medidos.
    gInputNodeForceStreamRunning.store(true, std::memory_order_release);
    int badTransport = 0, badHead = 0, mute = 0;
    for (int b = 0; b < 12; ++b) {
        const bool measured = b >= 3;
        if (b % 3 == 0) {   // sólo uno de cada tres bloques trae datos
            src.fill(chunk, kBlock);
            rig.node->processInputBlock(chunk.data(), kBlock, 2, InputNode::kCaptureXRunsUnknown);
        }
        const int64_t frameBefore = rig.playFrame();
        const int headBefore = rig.trackHead();
        out.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
        ASSERT_TRUE(rig.engine.renderBlock(out.data(), nullptr, kBlock));

        if (!measured) continue;
        badTransport += rig.playFrame() - frameBefore != kBlock;
        badHead += (rig.trackHead() - headBefore + kTrackFrames) % kTrackFrames != kBlock;
        mute += rmsOf(out) <= kAudible;
    }
    EXPECT_EQ(badTransport, 0) << "bloques en que el transport no avanzó exactamente un bloque";
    EXPECT_EQ(badHead, 0) << "bloques en que el cabezal de la pista no avanzó exactamente un bloque";
    EXPECT_EQ(mute, 0) << "bloques mudos con una pista sonando (la pista tiene que sonar siempre)";
}

// AC-065.2.1 — el camino DUAL con el oscilador apagado (INPUT_FX con monitoreo apagado y el modo
// dual encendido): `renderDualTouch` sin fuente válida.
// Atrapa: `renderDualTouch` con el oscilador apagado que llena ceros y sale sin pasar por el looper
// (la segunda de las dos ramas de D5 que hoy congelan el transport).
TEST(InputBusRender, AC_065_2_1_LooperAndTransportOncePerBlockInDualTouchWithTheOscillatorOff) {
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/false, /*instrument=*/false);
    rig.engine.setDualTouchMode(true);
    rig.recordTrack();
    ToneSource src;
    std::vector<float> out;
    for (int warm = 0; warm < 2; ++warm) ASSERT_TRUE(rig.step(Delivery::None, src, out));

    int badTransport = 0, badHead = 0, mute = 0;
    for (int b = 0; b < 6; ++b) {
        const int64_t frameBefore = rig.playFrame();
        const int headBefore = rig.trackHead();
        ASSERT_TRUE(rig.step(Delivery::None, src, out));
        badTransport += rig.playFrame() - frameBefore != kBlock;
        badHead += (rig.trackHead() - headBefore + kTrackFrames) % kTrackFrames != kBlock;
        mute += rmsOf(out) <= kAudible;
    }
    EXPECT_EQ(badTransport, 0);
    EXPECT_EQ(badHead, 0);
    EXPECT_EQ(mute, 0);
}

// ===========================================================================
// AC-065.2.2 — INPUT_FX por Oboe: UNA lectura del ring por bloque
// ===========================================================================

// AC-065.2.2 — un hilo de captura entrega `kBlock` frames por bloque de salida y el hilo de render
// los consume. En 1000 bloques cada bloque de salida trae los frames NUEVOS (la entrada de SU bloque,
// no una vieja ni un bloque desplazado) y ninguno sale mudo; el ring no cuenta lecturas parciales.
// Atrapa: el doble consumo de D6 (`captureMonitoringBlock` lee el ring y `renderInputFx` lo vuelve a
// leer: el segundo lector lo ve vacío y casi todo bloque sale mudo), una lectura que desfasa el ring
// un bloque o repite uno, y una carrera entre los dos hilos (TSan).
//
// «Frames nuevos» se mide contra la ENTRADA: el estímulo es ruido determinista, la cadena va vacía y
// el volumen en 1,0, así que la salida es la entrada con un retardo fijo (la latencia propia de la
// etapa de protección de la salida). Ese retardo se estima con los mismos datos y después cada bloque
// tiene que coincidir con la entrada retardada; si un bloque trae otro contenido, no coincide.
//
// Sincronización por contadores de bloque, no por tiempo: la captura escribe el bloque b recién
// cuando el render EMPEZÓ el b−1 (así los dos hilos se pisan de verdad —TSan los mira—, con a lo
// sumo dos bloques en el ring) y el render lee el b recién cuando la captura TERMINÓ de escribirlo.
// Debe correr limpio bajo TSan (SANITIZE=thread).
TEST(InputBusRender, AC_065_2_2_OboeInputFxReadsTheRingOncePerBlock) {
    constexpr int kBlocks = 1000;
    constexpr int kTotal = kBlocks * kBlock;
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);

    // Ruido determinista de 0,1 de amplitud (xorshift sobre el índice de muestra).
    std::vector<float> noise(static_cast<size_t>(kTotal));
    uint32_t state = 0x9E3779B9u;
    for (auto& v : noise) {
        state ^= state << 13; state ^= state >> 17; state ^= state << 5;
        v = 0.1f * (static_cast<float>(state) / 2147483648.0f - 1.0f);
    }
    auto fillBlock = [&](int b, std::vector<float>& stereo) {
        stereo.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
        for (int i = 0; i < kBlock; ++i) {
            const float v = noise[static_cast<size_t>(b) * kBlock + i];
            stereo[static_cast<size_t>(i) * 2] = v;
            stereo[static_cast<size_t>(i) * 2 + 1] = v;
        }
    };

    gInputNodeForceStreamRunning.store(true, std::memory_order_release);
    std::atomic<int> produced{0};   // bloques que la captura ya terminó de escribir
    std::atomic<int> started{0};    // bloques cuyo render ya empezó
    std::atomic<bool> abortRun{false};
    std::atomic<int> rejected{0};   // processInputBlock devolvió false (la captura "murió")

    std::thread capture([&] {
        std::vector<float> buf;
        for (int b = 0; b < kBlocks; ++b) {
            if (!spinUntil([&] { return started.load(std::memory_order_acquire) >= b
                                        || abortRun.load(std::memory_order_acquire); })
                || abortRun.load(std::memory_order_acquire)) {
                return;
            }
            fillBlock(b, buf);
            if (!rig.node->processInputBlock(buf.data(), kBlock, 2,
                                             InputNode::kCaptureXRunsUnknown)) {
                rejected.fetch_add(1, std::memory_order_relaxed);
            }
            produced.store(b + 1, std::memory_order_release);
        }
    });

    std::vector<float> left(static_cast<size_t>(kTotal), 0.0f);   // canal izquierdo de la salida
    std::vector<float> out(static_cast<size_t>(kBlock) * 2);
    int renderFailures = 0;
    bool timedOut = false;
    for (int b = 0; b < kBlocks; ++b) {
        if (!spinUntil([&] { return produced.load(std::memory_order_acquire) >= b + 1; })) {
            timedOut = true;
            break;
        }
        started.store(b + 1, std::memory_order_release);
        std::fill(out.begin(), out.end(), 0.0f);
        if (!rig.engine.renderBlock(out.data(), nullptr, kBlock)) ++renderFailures;
        for (int i = 0; i < kBlock; ++i) {
            left[static_cast<size_t>(b) * kBlock + i] = out[static_cast<size_t>(i) * 2];
        }
    }
    abortRun.store(true, std::memory_order_release);
    capture.join();

    ASSERT_FALSE(timedOut) << "la captura dejó de entregar: el test no pudo correr los 1000 bloques";
    EXPECT_EQ(renderFailures, 0);
    EXPECT_EQ(rejected.load(), 0) << "processInputBlock rechazó bloques: el gancho no está activo";

    // El retardo fijo: el D que mejor explica la salida con la entrada (ventana central).
    constexpr int kWinBegin = 100 * kBlock, kWinEnd = 140 * kBlock, kMaxDelay = 1200;
    int bestDelay = 0;
    double bestErr = 1e300;
    for (int d = 0; d <= kMaxDelay; ++d) {
        double err = 0.0;
        for (int n = kWinBegin; n < kWinEnd; ++n) {
            const double e = static_cast<double>(left[static_cast<size_t>(n)])
                           - static_cast<double>(noise[static_cast<size_t>(n - d)]);
            err += e * e;
        }
        if (err < bestErr) { bestErr = err; bestDelay = d; }
    }

    // Cada bloque (salteando el arranque del filtro de continua) = la entrada retardada.
    const double inputRms = rmsOf(noise);
    int muteBlocks = 0, wrongBlocks = 0, firstMute = -1, firstWrong = -1;
    for (int b = 4; b < kBlocks; ++b) {
        double err = 0.0, ref = 0.0, outEnergy = 0.0;
        for (int i = 0; i < kBlock; ++i) {
            const size_t n = static_cast<size_t>(b) * kBlock + i;
            const double o = left[n];
            const double want = noise[n - static_cast<size_t>(bestDelay)];
            err += (o - want) * (o - want);
            ref += want * want;
            outEnergy += o * o;
        }
        if (std::sqrt(outEnergy / kBlock) < 0.5 * inputRms) {
            if (muteBlocks++ == 0) firstMute = b;
        }
        if (err > 0.05 * ref) {
            if (wrongBlocks++ == 0) firstWrong = b;
        }
    }
    EXPECT_EQ(muteBlocks, 0)
        << "bloques de salida mudos (el primero: " << firstMute << ") con 192 frames nuevos en el ring: "
           "el ring se leyó dos veces y el segundo lector lo encontró vacío";
    EXPECT_EQ(wrongBlocks, 0)
        << "bloques que no traen los frames de SU bloque (el primero: " << firstWrong
        << "; retardo estimado " << bestDelay << " muestras)";
    EXPECT_LE(bestDelay, 2 * kBlock)
        << "la salida llega más de dos bloques tarde: el ring se está leyendo con atraso";
    EXPECT_EQ(rig.node->getMonitorPartialReads(), 0u)
        << "lecturas parciales del ring: el motor pidió más de lo que había";
    EXPECT_EQ(rig.node->getMonitorReadFailures(), 0u);
    EXPECT_EQ(rig.node->getMonitorOverflowBlocks(), 0u);
}

// ===========================================================================
// AC-065.1.7 — el volumen de monitoreo es un fader DESPUÉS de la cadena
// ===========================================================================

namespace {

enum class Path { Oboe, Callback };
enum class TrackRouting { None, PostChain, PreChain };

const char* name(Path p) { return p == Path::Oboe ? "Oboe (processInputBlock)" : "callback"; }

Delivery delivery(Path p) { return p == Path::Oboe ? Delivery::Oboe : Delivery::Callback; }

struct Scene {
    Path path = Path::Callback;
    float monitorVolume = 1.0f;
    float inputGainDb = 0.0f;
    // 0 = la entrada llega muda (ceros exactos). 0,1 y no más: a 0,4 el escalón de protección de la
    // salida ya comprime ~0,13 dB y la Δ de +6 dB deja de caber en ± 0,1.
    float inputAmp = 0.1f;
    float master = 1.0f;
    bool distortion = false;
    TrackRouting track = TrackRouting::None;
};

/// INPUT_FX con monitoreo encendido: `blocks` bloques de la escena; devuelve el audio de los
/// bloques [skip, blocks), estéreo concatenado. El volumen se fija ANTES del primer bloque, así que
/// la rampa del fader corre en el bloque 0 y `skip` la deja afuera.
std::vector<float> runInputFx(const Scene& s, int blocks, int skip) {
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    if (s.track != TrackRouting::None) {
        rig.recordTrack();
        rig.engine.getAudioLooper().setTrackSendToFx(kTrack, s.track == TrackRouting::PreChain);
    }
    rig.node->setInputGain(s.inputGainDb);
    rig.node->setMonitoringVolume(s.monitorVolume);
    rig.engine.setMasterVolume(s.master);
    if (s.distortion) {
        EXPECT_TRUE(rig.engine.addEffect(EffectType::DISTORTION));
        rig.engine.setParameter(0, 0, 1.0f);   // DRIVE = 1
        rig.engine.setParameter(0, 1, 1.0f);   // mix al máximo
    }

    ToneSource src(kToneHz, s.inputAmp);
    std::vector<float> out, all;
    for (int b = 0; b < blocks; ++b) {
        EXPECT_TRUE(rig.step(delivery(s.path), src, out));
        if (b >= skip) all.insert(all.end(), out.begin(), out.end());
    }
    return all;
}

constexpr int kLevelBlocks = 40;
constexpr int kLevelSkip = 8;

}  // namespace

/// Un test por camino de entrada, para que el reporte diga CUÁL cae (y para que un `ASSERT` del
/// camino de Oboe no tape el resultado del de callback).
#define WMA_BOTH_PATHS(Suite, Name)                                  \
    static void Name##Body(Path path);                               \
    TEST(Suite, Name##_Oboe) { Name##Body(Path::Oboe); }             \
    TEST(Suite, Name##_Callback) { Name##Body(Path::Callback); }     \
    static void Name##Body(Path path)


// AC-065.1.7 (a) — cadena vacía: 0,7 queda −3,1 ± 0,1 dB por debajo de 1,0, por los dos caminos.
// Atrapa: el volumen que no llega a la salida (el camino directo de hoy lo ignora: Δ = 0 dB), el
// que se aplica dos veces (−6,2 dB) y el motor que enmudece el bloque (D6 en Oboe: RMS 0).
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_a_EmptyChainSevenTenthsIsMinusThreePointOneDb) {
    SCOPED_TRACE(name(path));
    Scene full; full.path = path; full.monitorVolume = 1.0f;
    Scene low;  low.path = path;  low.monitorVolume = 0.7f;
    const auto outFull = runInputFx(full, kLevelBlocks, kLevelSkip);
    const auto outLow = runInputFx(low, kLevelBlocks, kLevelSkip);

    const double rmsFull = rmsOf(outFull);
    ASSERT_GT(rmsFull, kAudible) << "la referencia (volumen 1,0) no suena: el test no mide nada";
    ASSERT_GT(rmsOf(outLow), 0.0) << "con volumen 0,7 el bloque sale mudo";
    EXPECT_NEAR(dB(rmsOf(outLow), rmsFull), -3.1, 0.1);
}

// AC-065.1.7 (b) — con DISTORTION (DRIVE = 1) en la cadena, el fader va DESPUÉS: la entrada que ve el
// efecto es la misma con 0,7 que con 1,0, y por eso salida(0,7) ≈ 0,7 · salida(1,0) muestra a
// muestra (error relativo < 2 %). Hoy el volumen escala la entrada del efecto y dist(0,7x) ≠ 0,7·dist(x).
// La medida se valida contra un CONTROL del mismo test: la distorsión a ese nivel NO es lineal
// (dist(0,7x) se aparta de 0,7·dist(x) más de 10 %), o la igualdad sería trivial.
// Atrapa: el volumen de monitoreo aplicado antes de la cadena (ring escalado, D17).
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_b_TheEffectSeesTheSameInputAtAnyVolume) {
    SCOPED_TRACE(name(path));
    // El master a 0,25 deja la salida de la distorsión (≈ plena escala) lejos del escalón de protección
    // de la salida, que es no lineal: lo que se mide es el orden fader/cadena, no ese escalón.
    Scene full; full.path = path; full.distortion = true; full.monitorVolume = 1.0f;
    full.inputAmp = 0.2f; full.master = 0.25f;
    Scene low = full; low.monitorVolume = 0.7f;
    // Control: lo que ve la cadena si el 0,7 se aplicara a la ENTRADA (volumen 1,0, entrada · 0,7).
    Scene scaledInput = full; scaledInput.inputAmp = full.inputAmp * 0.7f;

    const auto outFull = runInputFx(full, kLevelBlocks, kLevelSkip);
    const auto outLow = runInputFx(low, kLevelBlocks, kLevelSkip);
    const auto outScaledInput = runInputFx(scaledInput, kLevelBlocks, kLevelSkip);
    ASSERT_GT(rmsOf(outFull), kAudible) << "la referencia no suena: el test no mide nada";
    ASSERT_EQ(outFull.size(), outLow.size());
    ASSERT_EQ(outFull.size(), outScaledInput.size());

    auto relativeError = [&](const std::vector<float>& candidate) {
        double num = 0.0, den = 0.0;
        for (size_t i = 0; i < outFull.size(); ++i) {
            const double want = 0.7 * static_cast<double>(outFull[i]);
            const double d = static_cast<double>(candidate[i]) - want;
            num += d * d;
            den += want * want;
        }
        return std::sqrt(num / den);
    };

    EXPECT_GT(relativeError(outScaledInput), 0.10)
        << "control inválido: la distorsión es lineal a este nivel, el test no distingue "
           "fader-antes de fader-después";
    EXPECT_LT(relativeError(outLow), 0.02)
        << "salida(0,7) no es 0,7 · salida(1,0): el efecto vio una entrada distinta";
}

// AC-065.1.7 (c) — una pista del looper con ruteo POST-cadena suena bit a bit igual con cualquier
// volumen de monitoreo (la entrada llega muda, así que sólo suena la pista).
// Atrapa: el fader aplicado después de la suma de pistas (D22: escalaría también al looper), y el
// volumen que se cuela por cualquier otro lado a la pista.
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_c_APostChainTrackIsBitIdenticalAtAnyVolume) {
    SCOPED_TRACE(name(path));
    auto render = [&](float volume) {
        Scene s; s.path = path; s.inputAmp = 0.0f; s.monitorVolume = volume;
        s.track = TrackRouting::PostChain;
        return runInputFx(s, kLevelBlocks, /*skip=*/0);   // TODO el audio, rampa incluida
    };
    const auto atUnity = render(1.0f);
    ASSERT_GT(rmsOf(atUnity), kAudible) << "la pista no suena: el test no mide nada";

    EXPECT_TRUE(bitIdentical(atUnity, render(0.7f)))
        << "una pista post-cadena cambió con el volumen de monitoreo en 0,7";
    EXPECT_TRUE(bitIdentical(atUnity, render(0.0f)))
        << "una pista post-cadena cambió con el volumen de monitoreo en 0,0";
}

// AC-065.1.7 (d) — una pista con ruteo PRE-cadena entra al bus que pasa por el fader: 0,7 la deja
// −3,1 ± 0,1 dB bajo 1,0.
// Atrapa: el fader en el lugar equivocado (antes del tap / sin pasar por las pistas pre-cadena, D22)
// y el motor que enmudece el bloque (D6).
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_d_APreChainTrackScalesWithTheFader) {
    SCOPED_TRACE(name(path));
    Scene full; full.path = path; full.inputAmp = 0.0f; full.monitorVolume = 1.0f;
    full.track = TrackRouting::PreChain;
    Scene low = full; low.monitorVolume = 0.7f;
    const auto outFull = runInputFx(full, kLevelBlocks, kLevelSkip);
    const auto outLow = runInputFx(low, kLevelBlocks, kLevelSkip);

    ASSERT_GT(rmsOf(outFull), kAudible) << "la pista pre-cadena no suena: el test no mide nada";
    ASSERT_GT(rmsOf(outLow), 0.0) << "con volumen 0,7 el bloque sale mudo";
    EXPECT_NEAR(dB(rmsOf(outLow), rmsOf(outFull)), -3.1, 0.1);
}

// ===========================================================================
// AC-065.1.8 — la entrada por callback pasa por el DSP de entrada
// ===========================================================================

// AC-065.1.8 — +6 dB de ganancia de entrada se oyen +6 ± 0,1 dB a la entrada de la cadena (cadena
// vacía, volumen fijo: Δ a la salida entre 0 dB y +6 dB). El fader va después, así que no cambia la Δ.
// Atrapa: el camino directo que copia la entrada cruda, sin ganancia (D18): Δ = 0 dB.
TEST(InputBusDirect, AC_065_1_8_InputGainActsOnTheCallbackPath) {
    Scene flat; flat.path = Path::Callback; flat.inputGainDb = 0.0f;
    Scene hot = flat; hot.inputGainDb = 6.0f;
    const auto outFlat = runInputFx(flat, kLevelBlocks, kLevelSkip);
    const auto outHot = runInputFx(hot, kLevelBlocks, kLevelSkip);

    ASSERT_GT(rmsOf(outFlat), kAudible) << "la referencia (0 dB) no suena: el test no mide nada";
    EXPECT_NEAR(dB(rmsOf(outHot), rmsOf(outFlat)), 6.0, 0.1);

    // Y el volumen no cambia la Δ: el fader está DESPUÉS de la ganancia.
    flat.monitorVolume = 0.7f;
    hot.monitorVolume = 0.7f;
    const auto lowFlat = runInputFx(flat, kLevelBlocks, kLevelSkip);
    const auto lowHot = runInputFx(hot, kLevelBlocks, kLevelSkip);
    ASSERT_GT(rmsOf(lowFlat), kAudible);
    EXPECT_NEAR(dB(rmsOf(lowHot), rmsOf(lowFlat)), 6.0, 0.1);
}

// AC-065.1.8 — tras 2 s (500 bloques de 192 frames, contados, no tiempo real) en INPUT_FX por
// callback, pasar a MIX: el mic sale con ≤ 1 bloque de atraso respecto de la MISMA escena arrancada
// sin pasado. El marcador es ruido blanco determinista que entra en el frame 0 del bloque del cambio
// (el tono viejo, 1013 Hz, es lo que saldría del ring si hubiera quedado lleno de entrada vieja).
// El atraso se mide por correlación cruzada entre la salida de la referencia y la del caso: el pico
// cae en el atraso real y no depende de la rampa del mezclador de MIX (~10 bloques), que escala las
// dos salidas por igual y sólo ensancha el pico; un detector de umbral de amplitud (onset) la leía
// 40-50 frames corta y dejaba pasar 240 frames de atraso. La latencia de la cadena (limitador,
// filtros) está en las dos salidas y se cancela. Techo: `kBlock` (1 bloque).
// Atrapa: `processDirectInputBlock` escribiendo el ring de monitoreo sin que nadie lo lea (D18): al
// pasar a MIX el mic sale atrasado y por la salida sigue el tono de los 2 s anteriores.
// Mutante verificado: el pasado verdadero atrasado D frames (una línea de retardo que `processDirectInputBlock`
// alimenta con la entrada real y que el nodo lee en MIX; independiente del ring de 1 s, para que
// D = 12000 y 48000 quepan). Lag / pico normalizado / tono viejo / resultado:
//   D = 0 -> 0 / 1,000 / 0,00073 / pasa;     D = 192 -> 192 / 0,994 / 0,00097 / pasa;
//   D = 193 -> 193 / 0,994 / 0,00096 / cae;  D = 240 -> 240 / 0,991 / 0,00117 / cae;
//   D = 481 -> 481 / 0,964 / 0,00165 / cae;  D = 600 -> 600 / 0,945 / 0,00092 / cae;
//   D = 1000 -> 1000 / 0,877 / 0,01142 / cae; D = 2400 -> 818 / 0,050 / 0,099 / cae;
//   D = 12000 -> 936 / 0,026 / 0,128 / cae;  D = 48000 -> 1023 / 0,026 / 0,128 / cae.
// Con D mayor que la ventana (`kMaxLag`) el lag es espurio: lo atrapan el pico y el tono viejo.
// Y el mutante «`processDirectInputBlock` escribe el ring de monitoreo» (pico 0,026, tono 0,128): cae.
// AC-065.1.8
TEST(InputBusDirect, AC_065_1_8_SwitchingToMixAfterTwoSecondsHasNoLag) {
    constexpr int kTwoSecondsInBlocks = 2 * kRate / kBlock;   // 500
    constexpr int kProbe = 16;
    constexpr int kMaxLag = 6 * kBlock;
    constexpr int kStaleFrom = 5 * kBlock;
    // Umbrales medidos (mutante de atraso real, MUT_D frames; ver abajo). Pico normalizado: D = 0 y
    // D = 192 dan 1,000 y 0,994; con D >= 2400 el mayor pico espurio es 0,050. Mínimo 0,5: margen de
    // 10x sobre el espurio y 2x bajo el válido. Tono viejo (1013 Hz) en la salida desde el frame
    // `kStaleFrom`: D = 0 y 192 dan 0,00073 y 0,00097; D >= 2400 da >= 0,099 (tono 0,2 de entrada).
    // Máximo 0,01: 10x sobre el válido y 10x bajo el viejo.
    constexpr double kMinPeak = 0.5;
    constexpr double kStaleMax = 0.01;

    // Ruido blanco determinista (LCG), el mismo para la referencia y el caso.
    struct Noise {
        uint32_t state = 12345u;
        void fill(std::vector<float>& stereo, int frames) {
            stereo.assign(static_cast<size_t>(frames) * 2, 0.0f);
            for (int i = 0; i < frames; ++i) {
                state = state * 1664525u + 1013904223u;
                const float v = 0.4f * (static_cast<float>(state >> 8) / 16777216.0f - 0.5f);
                stereo[static_cast<size_t>(i) * 2] = v;
                stereo[static_cast<size_t>(i) * 2 + 1] = v;
            }
        }
    };

    auto renderProbe = [&](Rig& rig, Noise& noise, std::vector<float>& probe) {
        std::vector<float> out;
        for (int b = 0; b < kProbe; ++b) {
            noise.fill(rig.in, kBlock);
            out.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
            if (!rig.engine.renderBlock(out.data(), rig.in.data(), kBlock)) return false;
            probe.insert(probe.end(), out.begin(), out.end());
        }
        return true;
    };

    // Atraso de `probe` respecto de `ref`: el lag que maximiza la correlación cruzada NORMALIZADA
    // (canal izquierdo, sobre la ventana comparada), y ese pico.
    struct Lag { int lag = -1; double peak = 0.0; };
    auto lagOf = [&](const std::vector<float>& ref, const std::vector<float>& probe) {
        const int n = kProbe * kBlock;
        Lag best;
        for (int lag = 0; lag <= kMaxLag; ++lag) {
            double acc = 0.0, nr = 0.0, np = 0.0;
            for (int i = lag; i < n; ++i) {
                const double p = probe[static_cast<size_t>(i) * 2];
                const double r = ref[static_cast<size_t>(i - lag) * 2];
                acc += p * r;
                np += p * p;
                nr += r * r;
            }
            const double norm = std::sqrt(nr * np);
            const double peak = norm > 0.0 ? acc / norm : 0.0;
            if (peak > best.peak) best = {lag, peak};
        }
        return best;
    };

    // El MIX de referencia: marcador desde el primer bloque, sin pasado.
    std::vector<float> refProbe;
    {
        Rig rig;
        rig.setScene(Mode::Mix, /*monitoring=*/true, /*instrument=*/false);
        Noise noise;
        ASSERT_TRUE(renderProbe(rig, noise, refProbe));
        ASSERT_GT(rmsOf(refProbe), kAudible) << "el MIX de referencia no deja pasar el marcador";
    }

    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    ToneSource src(kToneHz, 0.2f);
    std::vector<float> out;
    for (int b = 0; b < kTwoSecondsInBlocks; ++b) {
        ASSERT_TRUE(rig.step(Delivery::Callback, src, out));
    }
    ASSERT_GT(rmsOf(out), kAudible) << "durante los 2 s el INPUT_FX por callback tiene que sonar";

    rig.engine.setOscillatorEnabled(true);   // INPUT_FX → MIX (el oscilador sigue en amplitud 0)
    Noise noise;
    std::vector<float> probe;
    ASSERT_TRUE(renderProbe(rig, noise, probe));

    const Lag found = lagOf(refProbe, probe);
    const double stale = toneAmplitude(probe.data() + static_cast<size_t>(kStaleFrom) * 2,
                                       kProbe * kBlock - kStaleFrom, kToneHz);
    ASSERT_GE(found.lag, 0) << "la salida no correlaciona con el marcador";
    EXPECT_GE(found.peak, kMinPeak)
        << "el marcador no está en la salida: pico de correlación normalizado " << found.peak
        << " (mínimo " << kMinPeak << ")";
    EXPECT_LT(stale, kStaleMax)
        << "sigue saliendo el tono de los 2 s anteriores (" << stale << ", máximo " << kStaleMax
        << "): el ring de monitoreo quedó lleno de entrada vieja";
    EXPECT_LE(found.lag, kBlock)
        << "el marcador sale " << found.lag << " frames más tarde que en la referencia sin pasado (techo: "
        << kBlock << "): más de 1 bloque de atraso del micrófono en MIX";
}

// D33 — con el stream propio del nodo corriendo (Android + LIBUSB + `wma_input_start`), el hilo de
// captura (`processInputBlock`) y el de salida (`renderBlock` con `in` no nulo) corren A LA VEZ y el
// callback es el ÚNICO productor del DSP de entrada: INPUT_FX lleva el tono de `in` (2917 Hz) y nada
// del tono que entrega el stream propio (1013 Hz, el de la entrada por defecto de Oboe), y los
// bloques del stream propio se cuentan como descartados.
// Sincronización por contadores de bloque (REQ-002), nunca por tiempo: la captura escribe el bloque b
// cuando el render empezó el b (se pisan de verdad) y el render b+1 sale cuando la captura lo terminó.
// Atrapa: el stream propio que escribe el DSP de entrada cuando el callback trae la entrada (la D33
// vieja): la salida lleva el tono de la captura y se pierde la guitarra del DAC USB.
// AC-065.1.8
TEST(InputBusRender, D33_CallbackInputIsTheOnlyProducerWhileTheOwnStreamRuns) {
    constexpr int kBlocks = 400;
    constexpr double kInHz = 2917.0;
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);

    gInputNodeForceStreamRunning.store(true, std::memory_order_release);
    std::atomic<int> produced{0};
    std::atomic<int> started{0};
    std::atomic<bool> abortRun{false};
    std::atomic<int> rejected{0};

    std::thread capture([&] {
        ToneSource mic(kToneHz, 0.2f);
        std::vector<float> buf;
        for (int b = 0; b < kBlocks; ++b) {
            if (!spinUntil([&] { return started.load(std::memory_order_acquire) >= b + 1
                                        || abortRun.load(std::memory_order_acquire); })
                || abortRun.load(std::memory_order_acquire)) {
                return;
            }
            mic.fill(buf, kBlock);
            if (!rig.node->processInputBlock(buf.data(), kBlock, 2,
                                             InputNode::kCaptureXRunsUnknown)) {
                rejected.fetch_add(1, std::memory_order_relaxed);
            }
            produced.store(b + 1, std::memory_order_release);
        }
    });

    ToneSource callbackIn(kInHz, 0.5f);
    std::vector<float> in, out;
    int renderFailures = 0, quietBlocks = 0, leakBlocks = 0, firstBad = -1;
    bool timedOut = false;
    for (int b = 0; b < kBlocks; ++b) {
        if (!spinUntil([&] { return produced.load(std::memory_order_acquire) >= b; })) {
            timedOut = true;
            break;
        }
        started.store(b + 1, std::memory_order_release);
        callbackIn.fill(in, kBlock);
        out.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
        if (!rig.engine.renderBlock(out.data(), in.data(), kBlock)) ++renderFailures;
        if (b < 8) continue;   // arranque del DC blocker y del limitador de salida
        const bool quiet = toneAmplitude(out.data(), kBlock, kInHz) < 0.1;
        const bool leak = toneAmplitude(out.data(), kBlock, kToneHz) > 0.06;
        quietBlocks += quiet;
        leakBlocks += leak;
        if ((quiet || leak) && firstBad < 0) firstBad = b;
    }
    abortRun.store(true, std::memory_order_release);
    capture.join();

    ASSERT_FALSE(timedOut) << "la captura dejó de entregar: el test no pudo correr los bloques";
    EXPECT_EQ(renderFailures, 0);
    EXPECT_EQ(rejected.load(), 0) << "processInputBlock rechazó bloques: el gancho no está activo";
    EXPECT_EQ(quietBlocks, 0) << "bloques sin el tono de `in` (el primero: " << firstBad << ")";
    EXPECT_EQ(leakBlocks, 0)
        << "bloques con el tono de la captura (el primero: " << firstBad
        << "): el stream propio escribió el DSP de entrada con el callback entregando la entrada";
    EXPECT_GT(rig.node->getOwnStreamBlocksDropped(), 0u)
        << "el stream propio no descartó ningún bloque";
}

// D33 — la transición. El stream propio corre todo el tiempo y el backend alterna bloque a bloque
// entre entregar la entrada por callback y no entregarla (y el gancho de test arranca y para el
// stream propio): en cada borde los dos hilos pueden llegar al DSP de entrada a la vez, y lo único
// que los ordena es la bandera de exclusión sin espera. Bajo TSan (con `halt_on_error`) una escritura
// concurrente al DC blocker, a la compuerta o al `AnalysisRing` mata el proceso. Pacing por contadores
// de bloque (REQ-002).
// Atrapa: la bandera de exclusión que falta (o el chequeo por bloque sin ella): un bloque con dos
// escritores en cada arranque o parada del stream propio.
// AC-065.1.8
TEST(InputBusRender, D33_TransitionBetweenCallbackAndOwnStreamHasOneWriterAtATime) {
    constexpr int kBlocks = 400;
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);

    std::atomic<int> produced{0};
    std::atomic<int> started{0};
    std::atomic<bool> abortRun{false};
    std::thread capture([&] {
        ToneSource mic(kCaptureHz, 0.2f);
        std::vector<float> buf;
        for (int b = 0; b < kBlocks; ++b) {
            if (!spinUntil([&] { return started.load(std::memory_order_acquire) >= b + 1
                                        || abortRun.load(std::memory_order_acquire); })
                || abortRun.load(std::memory_order_acquire)) {
                return;
            }
            mic.fill(buf, kBlock);
            rig.node->processInputBlock(buf.data(), kBlock, 2, InputNode::kCaptureXRunsUnknown);
            produced.store(b + 1, std::memory_order_release);
        }
    });

    ToneSource callbackIn(2917.0, 0.5f);
    std::vector<float> in, out;
    int renderFailures = 0;
    bool timedOut = false;
    for (int b = 0; b < kBlocks; ++b) {
        if (!spinUntil([&] { return produced.load(std::memory_order_acquire) >= b; })) {
            timedOut = true;
            break;
        }
        // El stream propio "arranca y para" por el gancho y la entrega alterna por callback: los
        // dos bordes (D33 se publica / se retira) pasan cada pocos bloques.
        gInputNodeForceStreamRunning.store(b % 5 != 4, std::memory_order_release);
        started.store(b + 1, std::memory_order_release);
        callbackIn.fill(in, kBlock);
        out.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
        const bool delivers = (b / 3) % 2 == 0;
        if (!rig.engine.renderBlock(out.data(), delivers ? in.data() : nullptr, kBlock)) {
            ++renderFailures;
        }
    }
    abortRun.store(true, std::memory_order_release);
    capture.join();
    gInputNodeForceStreamRunning.store(false, std::memory_order_release);

    ASSERT_FALSE(timedOut) << "la captura dejó de entregar: el test no pudo correr los bloques";
    EXPECT_EQ(renderFailures, 0);
    EXPECT_GT(rig.node->getOwnStreamBlocksDropped(), 0u);
}

// D33 en MIX — el mic entra por `feedExternalInput` (oscilador encendido, entrada por callback) con el
// stream propio forzado y su hilo de captura activo: sale el mic de `in` (2917 Hz) y nada del que
// entrega el stream propio. En master los dos escribían el mismo ring de monitoreo y el DSP.
// Atrapa: el stream propio que escribe el DSP y el ring de monitoreo de MIX cuando el callback trae
// la entrada: la salida mezcla (o reemplaza) el mic con el de la captura.
// AC-065.1.7
TEST(InputBusRender, D33_MixCallbackInputIsTheOnlyProducerWhileTheOwnStreamRuns) {
    constexpr double kInHz = 2917.0;
    Rig rig;
    rig.setScene(Mode::Mix, /*monitoring=*/true, /*instrument=*/false);
    rig.startOwnStream();
    ToneSource src(kInHz, 0.2f);
    std::vector<float> out;
    int quiet = 0, leak = 0, firstBad = -1;
    constexpr int kBlocks = 120, kWarm = 24;   // la rampa del mezclador de MIX dura ~10 bloques
    for (int b = 0; b < kBlocks; ++b) {
        ASSERT_TRUE(rig.step(Delivery::Callback, src, out));
        if (b < kWarm) continue;
        const bool q = toneAmplitude(out.data(), kBlock, kInHz) < 0.05;
        const bool l = toneAmplitude(out.data(), kBlock, kCaptureHz) > 0.02;
        quiet += q;
        leak += l;
        if ((q || l) && firstBad < 0) firstBad = b;
    }
    EXPECT_EQ(quiet, 0) << "bloques sin el mic de `in` (el primero: " << firstBad << ")";
    EXPECT_EQ(leak, 0) << "bloques con el tono del stream propio (el primero: " << firstBad << ")";
    EXPECT_GT(rig.node->getOwnStreamBlocksDropped(), 0u);
}

namespace {

/// D33 — republicar el MISMO nodo (`wma_tuner_start` lo hace cada vez) no borra la entrega externa:
/// con el callback trayendo la entrada y el stream propio forzado, un bloque de captura que llega
/// entre la republicación y el próximo `renderBlock` se descarta. Un solo hilo: se secuencia.
void expectRepublishKeepsExternalDelivery(Mode mode) {
    constexpr double kInHz = 2917.0;
    constexpr int kWarm = 40, kAfter = 24;   // la rampa del mezclador de MIX dura ~10 bloques
    Rig rig;
    rig.setScene(mode, /*monitoring=*/true, /*instrument=*/false);
    gInputNodeForceStreamRunning.store(true, std::memory_order_release);
    ToneSource src(kInHz, 0.2f);
    ToneSource mic(kCaptureHz, 0.2f);
    std::vector<float> out, capture;
    auto render = [&] {
        src.fill(rig.in, kBlock);
        out.assign(static_cast<size_t>(kBlock) * 2, 0.0f);
        return rig.engine.renderBlock(out.data(), rig.in.data(), kBlock);
    };
    for (int b = 0; b < kWarm; ++b) ASSERT_TRUE(render());

    const uint64_t droppedBefore = rig.node->getOwnStreamBlocksDropped();
    rig.engine.setInputNode(rig.node);   // el MISMO puntero
    mic.fill(capture, kBlock);
    rig.node->processInputBlock(capture.data(), kBlock, 2, InputNode::kCaptureXRunsUnknown);
    EXPECT_EQ(rig.node->getOwnStreamBlocksDropped(), droppedBefore + 1)
        << "el bloque de captura entre la republicación y el próximo render no se descartó";

    int leak = 0, firstBad = -1;
    for (int b = 0; b < kAfter; ++b) {
        ASSERT_TRUE(render());
        if (toneAmplitude(out.data(), kBlock, kCaptureHz) > 0.02) {
            if (firstBad < 0) firstBad = b;
            ++leak;
        }
    }
    EXPECT_EQ(leak, 0) << "bloques con el tono de la captura tras republicar (el primero: "
                       << firstBad << ")";
}

}  // namespace

// D33 — republicar el mismo nodo con el stream propio corriendo (el afinador, sobre Guitar FX con
// LIBUSB). En INPUT_FX por el camino directo.
// Atrapa: `setInputNode` que baja la entrega externa al republicar el mismo nodo: hasta un bloque de
// captura entra al DSP de entrada en la ventana hasta el próximo `onAudioReady`.
// AC-065.1.8
TEST(InputBusDirect, D33_RepublishingTheSameNodeKeepsTheExternalDeliveryInputFx) {
    expectRepublishKeepsExternalDelivery(Mode::InputFx);
}

// Atrapa: lo mismo en MIX (`feedExternalInput`, oscilador encendido).
// AC-065.1.7
TEST(InputBusRender, D33_RepublishingTheSameNodeKeepsTheExternalDeliveryMix) {
    expectRepublishKeepsExternalDelivery(Mode::Mix);
}

// AC-065.1.8 — condición de modo de D18: INPUT_FX con el monitoreo APAGADO no suena en el camino
// directo — sólo se oye lo que ponga el looper, y acá no hay pista.
// Atrapa: el camino directo que entra a INPUT_FX con el monitoreo apagado (hoy lo hace: la
// condición del directo es «hay entrada y el oscilador está apagado», sin mirar el monitoreo).
TEST(InputBusDirect, D18_InputFxWithMonitoringOffIsSilentOnTheCallbackPath) {
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/false, /*instrument=*/false);
    ToneSource src(kToneHz, 0.2f);
    std::vector<float> out, all;
    for (int b = 0; b < 12; ++b) {
        ASSERT_TRUE(rig.step(Delivery::Callback, src, out));
        if (b >= 4) all.insert(all.end(), out.begin(), out.end());
    }
    EXPECT_LT(rmsOf(all), 1e-3)
        << "INPUT_FX con el monitoreo apagado dejó pasar el micrófono";
}

// ===========================================================================
// AC-065.1.9 — el motor sin correr también lleva el fader
// ===========================================================================

// AC-065.1.9 — motor sin correr (`handleNotRunning`), monitoreo encendido, entrada no nula, volumen de
// monitoreo 0,0 → salida EXACTAMENTE cero (después del bloque de la rampa). El control positivo del
// mismo test: con volumen 1,0 la misma entrada suena.
// Atrapa: sacar el volumen del ring (D17) sin ponerle el fader a `handleNotRunning` (D22): el motor
// parado entregaría el micrófono a pleno nivel aunque el volumen esté en cero.
TEST(InputBusFader, AC_065_1_9_AStoppedEngineHonoursAMonitoringVolumeOfZero) {
    AudioEngine engine;   // nunca arrancado: onAudioReady() cae en handleNotRunning()
    auto node = std::make_shared<InputNode>();
    node->prepare(kRate, 4096);
    node->setInputGain(0.0f);
    node->setMonitoringVolume(1.0f);
    node->setMonitoringEnabled(true);
    engine.setInputNode(node);
    engine.setMasterVolume(1.0f);

    ToneSource src(kToneHz, 0.2f);
    std::vector<float> in, out;
    auto block = [&] {
        src.fill(in, kBlock);
        out.assign(static_cast<size_t>(kBlock) * 2, 0.5f);   // basura a propósito: tiene que pisarla
        engine.onAudioReady(out.data(), in.data(), kBlock);
    };

    for (int b = 0; b < 6; ++b) block();
    ASSERT_GT(rmsOf(out), kAudible)
        << "con volumen 1,0 el motor parado tiene que dejar pasar el micrófono, o el test no mide nada";

    node->setMonitoringVolume(0.0f);
    block();   // el bloque de la rampa 1,0 → 0,0
    for (int b = 0; b < 3; ++b) {
        block();
        for (size_t i = 0; i < out.size(); ++i) {
            ASSERT_EQ(out[i], 0.0f) << "muestra " << i << " del bloque " << b
                                    << " tras el cambio: con volumen 0,0 la salida debe ser cero exacto";
        }
    }

    engine.setInputNode(nullptr);
}

namespace {

/// Los DOS primeros bloques del motor, sin calentamiento, con la entrada pedida (concatenados). Dos
/// y no uno: el limitador de salida del camino completo retiene 5 ms (240 frames > un bloque de
/// 192), así que lo que el fader hace en el bloque 0 se oye en la cabeza del bloque 1.
std::vector<float> firstBlocks(Mode mode, Delivery d, float volume, float inputAmp) {
    Rig rig;
    rig.setScene(mode, /*monitoring=*/true, /*instrumentOn=*/false);
    rig.node->setMonitoringVolume(volume);
    ToneSource src(kToneHz, inputAmp);
    std::vector<float> out, all;
    for (int b = 0; b < 2; ++b) {
        EXPECT_TRUE(rig.step(d, src, out));
        all.insert(all.end(), out.begin(), out.end());
    }
    return all;
}

/// Con volumen 0,0 los dos primeros bloques no llevan micrófono: son bit a bit los de la misma
/// escena con la entrada muda (no se afirma «cero» a secas: el arranque de la cadena de salida deja
/// un residuo de ~6e-6 que no es del micrófono, con o sin entrada). El control: con volumen 1,0 la
/// misma entrada SÍ cambia la salida, o la igualdad sería trivial.
void expectFirstBlocksHaveNoMicAtZeroVolume(Mode mode, Delivery d) {
    const auto muted = firstBlocks(mode, d, 0.0f, 0.2f);
    const auto silentInput = firstBlocks(mode, d, 0.0f, 0.0f);
    ASSERT_EQ(muted.size(), silentInput.size());
    for (size_t i = 0; i < muted.size(); ++i) {
        ASSERT_EQ(muted[i], silentInput[i])
            << "muestra " << i << " de los dos primeros bloques: con volumen 0,0 el micrófono no puede "
               "sonar (el fader partió de un valor previo que nadie puso)";
    }
    EXPECT_FALSE(bitIdentical(firstBlocks(mode, d, 1.0f, 0.2f), silentInput))
        << "control: con volumen 1,0 la entrada tiene que llegar a la salida en los primeros bloques";
}

}  // namespace

// AC-065.1.9 — motor parado: el primer bloque con volumen 0,0 y monitoreo encendido sale en cero
// exacto desde la muestra 0, sin calentamiento (el escenario: setInputNode y onAudioReady).
// Atrapa: el fader que arranca en 1,0 sin cebado (`mMonitorVolumePrev{1.0f}`): el primer bloque saca
// el micrófono con una rampa de 1 a 0.
TEST(InputBusFader, AC_065_1_9_AStoppedEngineFirstBlockAtZeroVolumeIsSilent) {
    AudioEngine engine;   // nunca arrancado
    auto node = std::make_shared<InputNode>();
    node->prepare(kRate, 4096);
    node->setInputGain(0.0f);
    node->setMonitoringVolume(0.0f);
    node->setMonitoringEnabled(true);
    engine.setInputNode(node);
    engine.setMasterVolume(1.0f);

    ToneSource src(kToneHz, 0.2f);
    std::vector<float> in, out(static_cast<size_t>(kBlock) * 2, 0.5f);
    src.fill(in, kBlock);
    engine.onAudioReady(out.data(), in.data(), kBlock);
    for (size_t i = 0; i < out.size(); ++i) {
        ASSERT_EQ(out[i], 0.0f) << "muestra " << i << " del primer bloque con el motor parado";
    }
    engine.setInputNode(nullptr);
}

// AC-065.1.7 — la primera entrada a INPUT_FX, por los dos caminos, con volumen 0,0: sin micrófono
// desde la muestra 0. Atrapa: el mismo arranque en 1,0 (rampa 1 → 0 en el primer bloque).
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_h_FirstInputFxBlockAtZeroVolumeIsSilent) {
    SCOPED_TRACE(name(path));
    expectFirstBlocksHaveNoMicAtZeroVolume(Mode::InputFx, delivery(path));
}

// AC-065.1.7 — la primera entrada a MIX, con volumen 0,0: sin micrófono desde la muestra 0.
// Atrapa: el mismo arranque en 1,0 en el fader de MIX.
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_i_FirstMixBlockAtZeroVolumeIsSilent) {
    SCOPED_TRACE(name(path));
    expectFirstBlocksHaveNoMicAtZeroVolume(Mode::Mix, delivery(path));
}

namespace {

/// El nodo con el monitoreo a 1,0 suena, se RETIRA (`setInputNode(nullptr)`, bloques sin nodo), y se
/// republica con el volumen en `volumeAfter` y la entrada en `micAmpAfter`. Devuelve los DOS primeros
/// bloques tras la republicación (el limitador de la salida retiene 5 ms: lo que el fader hace en el
/// bloque 0 se oye en la cabeza del bloque 1).
std::vector<float> blocksAfterRepublishing(Mode mode, float volumeAfter, float micAmpAfter) {
    Rig rig;
    rig.setScene(mode, /*monitoring=*/true, /*instrumentOn=*/false);
    rig.node->setMonitoringVolume(1.0f);
    ToneSource src(kToneHz, 0.2f);
    std::vector<float> out, all;
    for (int b = 0; b < 12; ++b) EXPECT_TRUE(rig.step(Delivery::Callback, src, out));

    rig.engine.setInputNode(nullptr);
    for (int b = 0; b < 8; ++b) EXPECT_TRUE(rig.step(Delivery::Callback, src, out));

    rig.node->setMonitoringVolume(volumeAfter);
    rig.engine.setInputNode(rig.node);
    src.setAmp(micAmpAfter);
    for (int b = 0; b < 2; ++b) {
        EXPECT_TRUE(rig.step(Delivery::Callback, src, out));
        all.insert(all.end(), out.begin(), out.end());
    }
    return all;
}



void expectRepublishedNodeAtZeroVolumeHasNoMic(Mode mode) {
    const auto muted = blocksAfterRepublishing(mode, 0.0f, 0.2f);
    const auto silentInput = blocksAfterRepublishing(mode, 0.0f, 0.0f);
    ASSERT_EQ(muted.size(), silentInput.size());
    for (size_t i = 0; i < muted.size(); ++i) {
        ASSERT_EQ(muted[i], silentInput[i])
            << "muestra " << i << " tras republicar el nodo: con volumen 0,0 el micrófono no puede "
               "sonar (el fader partió del volumen de antes de retirar el nodo)";
    }
    EXPECT_FALSE(bitIdentical(blocksAfterRepublishing(mode, 1.0f, 0.2f), silentInput))
        << "control: con volumen 1,0 la entrada tiene que llegar a la salida";
}

}  // namespace

// AC-065.1.9 (D29) — el cebado del fader se borra cuando el bloque anterior NO tenía nodo: tras retirar
// el nodo y republicarlo con el volumen en 0,0 (y el monitoreo encendido), el primer bloque sale sin mic,
// bit a bit igual al de la misma escena con la entrada muda. Control: con volumen 1,0 la entrada SÍ suena.
// Atrapa: la rama sin nodo de `beginMonitorFader` que no baja `mMonitorVolumePrimed`: el fader parte del
// 1,0 de antes de retirar el nodo y el primer bloque saca el mic con una rampa de 1 a 0.
TEST(InputBusFader, AC_065_1_9_RepublishedNodeAtZeroVolumeHasNoMicInInputFx) {
    expectRepublishedNodeAtZeroVolumeHasNoMic(Mode::InputFx);
}

// AC-065.1.9 (D29) — lo mismo en MIX.
// Atrapa: el mismo cebado que sobrevive al retiro del nodo, en el fader de MIX.
TEST(InputBusFader, AC_065_1_9_RepublishedNodeAtZeroVolumeHasNoMicInMix) {
    expectRepublishedNodeAtZeroVolumeHasNoMic(Mode::Mix);
}

// Camino directo: un bloque con más frames de los que entran en el temporal de la etapa de salida
// (4096 frames; no lo alcanza `renderBlock`, que respeta el máximo declarado, sino el backend) no
// puede dejar en `outputData` lo que había: el bloque sale en cero.
// Atrapa: el `return CONTINUE` de esa guarda sin poner la salida en cero: el parlante repite basura.
TEST(InputBusGuard, DirectPathZeroesTheOutputWhenTheTempBufferIsTooSmall) {
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    constexpr int kHuge = 4097;   // el temporal reserva 8192 muestras = 4096 frames estéreo
    std::vector<float> in(static_cast<size_t>(kHuge) * 2, 0.2f);
    std::vector<float> out(static_cast<size_t>(kHuge) * 2, 0.5f);   // basura a propósito
    rig.engine.onAudioReady(out.data(), in.data(), kHuge);
    for (size_t i = 0; i < out.size(); ++i) {
        ASSERT_EQ(out[i], 0.0f) << "muestra " << i << ": el bloque no se entregó y la salida no es cero";
    }
}

// ===========================================================================
// Guardas de no-regresión del camino directo (no-negociable de negocio de S1: lo que hoy suena y la
// etapa no nombra, suena igual). Corren contra master 96ad6361 y contra la rama.
// ===========================================================================

namespace {

constexpr int kFadeMs = 20;                    // 960 frames = 5 bloques de kBlock
constexpr int kFadeBlocks = 6;                 // un bloque más que el fade, para estar en régimen

/// `blocks` bloques por el camino de entrada pedido; devuelve el audio concatenado.
std::vector<float> renderBlocks(Rig& rig, Delivery d, ToneSource& src, int blocks) {
    std::vector<float> out, all;
    for (int b = 0; b < blocks; ++b) {
        EXPECT_TRUE(rig.step(d, src, out));
        all.insert(all.end(), out.begin(), out.end());
    }
    return all;
}

}  // namespace

// AC-065.2.1 — INPUT_FX por el camino directo (renderBlock con entrada), una pista sonando: pausar con
// fade deja la salida en cero EXACTO (la pausa silencia los loops, como hoy) y reanudar los devuelve.
// Control positivo del mismo test: antes de pausar la pista suena.
// Atrapa: el fade aplicado antes del looper en el camino directo (la convergencia de D18 dejaba los
// loops sonando en pausa). Corre también con el stream propio forzado (D33, AC-065.2.1).
TEST(InputBusGuard, AC_065_2_1_DirectPathPausedSilencesTheLoops) {
  for (bool ownStream : {false, true}) {
    SCOPED_TRACE(ownStream ? "con el stream propio forzado (D33)" : "sin stream propio");
    Rig rig;
    if (ownStream) rig.startOwnStream();
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    rig.recordTrack();
    ToneSource src(kToneHz, 0.0f);   // entrada muda: lo único que suena es el looper
    renderBlocks(rig, Delivery::Callback, src, 4);
    ASSERT_GT(rmsOf(renderBlocks(rig, Delivery::Callback, src, 4)), kAudible)
        << "la pista no suena antes de pausar: el test no mide nada";

    rig.engine.pauseWithFade(kFadeMs);
    renderBlocks(rig, Delivery::Callback, src, kFadeBlocks);
    const auto paused = renderBlocks(rig, Delivery::Callback, src, 4);
    for (size_t i = 0; i < paused.size(); ++i) {
        ASSERT_EQ(paused[i], 0.0f) << "muestra " << i << ": en pausa el looper no puede sonar";
    }

    rig.engine.resumeWithFade(kFadeMs);
    renderBlocks(rig, Delivery::Callback, src, kFadeBlocks);
    EXPECT_GT(rmsOf(renderBlocks(rig, Delivery::Callback, src, 4)), kAudible)
        << "al reanudar la pista tiene que volver";
  }
}

// AC-065.2.1 — la pausa también silencia el micrófono monitoreado del camino directo (sin pista), y el
// fade cierra la señal: el bloque de la rampa baja y no sube.
// Atrapa: el fade que no llega al mic en INPUT_FX por callback.
TEST(InputBusGuard, AC_065_2_1_DirectPathPausedSilencesTheMonitoredInput) {
  for (bool ownStream : {false, true}) {
    SCOPED_TRACE(ownStream ? "con el stream propio forzado (D33)" : "sin stream propio");
    Rig rig;
    if (ownStream) rig.startOwnStream();
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    ToneSource src(kToneHz, 0.2f);
    renderBlocks(rig, Delivery::Callback, src, 8);
    ASSERT_GT(rmsOf(renderBlocks(rig, Delivery::Callback, src, 4)), kAudible);

    rig.engine.pauseWithFade(kFadeMs);
    renderBlocks(rig, Delivery::Callback, src, kFadeBlocks);
    const auto paused = renderBlocks(rig, Delivery::Callback, src, 4);
    for (size_t i = 0; i < paused.size(); ++i) {
        ASSERT_EQ(paused[i], 0.0f) << "muestra " << i;
    }
  }
}

// AC-065.2.1 — el volumen del instrumento NO toca el camino directo (hoy no lo lleva): la salida de
// INPUT_FX por callback, con mic y pista, es bit a bit la misma con synthVolume 0,5 que con 1,0.
// Atrapa: el synthVolume aplicado en el camino directo al converger con applyEffectsAndLooper.
TEST(InputBusGuard, AC_065_2_1_DirectPathIgnoresTheSynthVolume) {
  for (bool ownStream : {false, true}) {
    SCOPED_TRACE(ownStream ? "con el stream propio forzado (D33)" : "sin stream propio");
    auto render = [ownStream](float synthVolume) {
        Rig rig;
        if (ownStream) rig.startOwnStream();
        rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
        rig.recordTrack();
        rig.engine.setSynthVolume(synthVolume);
        ToneSource src(kToneHz, 0.1f);
        return renderBlocks(rig, Delivery::Callback, src, 16);
    };
    const auto full = render(1.0f);
    ASSERT_GT(rmsOf(full), kAudible);
    EXPECT_TRUE(bitIdentical(full, render(0.5f)))
        << "el volumen del instrumento cambió la salida del camino directo";
  }
}

// AC-065.2.1 — en CHAOS_PAD y en MIX con entrada por callback la pausa NO silencia los loops (el fade
// va antes del looper, como hoy): la pista sigue sonando con el motor en pausa.
// Atrapa: arreglar la pausa del camino directo moviendo el fade después del looper para TODOS los
// caminos (los loops de las escenas de NoisyPad se callarían al cambiar de escena).
TEST(InputBusGuard, AC_065_2_1_PausedChaosPadAndMixKeepTheLoopsPlaying) {
    for (Mode mode : {Mode::ChaosPad, Mode::Mix}) {
      for (bool ownStream : {false, true}) {
        SCOPED_TRACE(std::string(name(mode)) + (ownStream ? ", con el stream propio forzado (D33)"
                                                          : ", sin stream propio"));
        Rig rig;
        if (ownStream) rig.startOwnStream();
        rig.setScene(mode, /*monitoring=*/true, /*instrument=*/false);
        rig.recordTrack();
        ToneSource src(kToneHz, 0.0f);
        renderBlocks(rig, Delivery::Callback, src, 4);

        rig.engine.pauseWithFade(kFadeMs);
        renderBlocks(rig, Delivery::Callback, src, kFadeBlocks);
        EXPECT_GT(rmsOf(renderBlocks(rig, Delivery::Callback, src, 4)), kAudible)
            << "con el motor en pausa el looper dejó de sonar";
      }
    }
}

// ===========================================================================
// Tests que matan mutantes de S1 (tabla de Mutación de la etapa)
// ===========================================================================

namespace {

/// MIX (oscilador encendido y mudo, monitoreo encendido): `blocks` bloques de la entrada a `volume`;
/// devuelve el audio de los bloques [skip, blocks).
std::vector<float> runMix(Path path, float volume, int blocks, int skip) {
    Rig rig;
    rig.setScene(Mode::Mix, /*monitoring=*/true, /*instrument=*/false);
    rig.node->setMonitoringVolume(volume);
    ToneSource src(kToneHz, 0.1f);
    std::vector<float> out, all;
    for (int b = 0; b < blocks; ++b) {
        EXPECT_TRUE(rig.step(delivery(path), src, out));
        if (b >= skip) all.insert(all.end(), out.begin(), out.end());
    }
    return all;
}

/// INPUT_FX con monitoreo encendido: graba una pista `kTrack` de un ciclo del bus (`kTrackFrames`)
/// con el volumen de monitoreo en `volume` y devuelve la toma, estéreo intercalada.
std::vector<float> recordTakeInInputFx(Path path, float volume) {
    Rig rig;
    rig.setScene(Mode::InputFx, /*monitoring=*/true, /*instrument=*/false);
    rig.node->setMonitoringVolume(volume);
    AudioLooper& looper = rig.engine.getAudioLooper();
    looper.setEnabled(true);
    EXPECT_TRUE(looper.prepareTrack(kTrack, kTrackFrames, kRate));
    looper.startRecording(kTrack);

    ToneSource src(kToneHz, 0.1f);
    std::vector<float> out;
    for (int done = 0; done < kTrackFrames; done += kBlock) {
        EXPECT_TRUE(rig.step(delivery(path), src, out));
    }
    looper.stopRecording();

    std::vector<float> take;
    take.reserve(static_cast<size_t>(kTrackFrames) * 2);
    const TrackBuffer& track = looper.getTrack(kTrack);
    for (int f = 0; f < kTrackFrames; ++f) {
        take.push_back(track.sampleAt(f, 0));
        take.push_back(track.sampleAt(f, 1));
    }
    return take;
}

}  // namespace

// AC-065.1.7 — D22 en MIX (variante e): al sumar el mic, el volumen de monitoreo 0,7 deja la salida
// −3,1 ± 0,1 dB bajo 1,0 (sin instrumento: sólo suena la entrada monitoreada).
// Atrapa: la suma de MIX que ignora el volumen de monitoreo (el ring ya no lo trae: Δ = 0 dB).
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_e_MixSumHonoursTheMonitoringVolume) {
    SCOPED_TRACE(name(path));
    const auto full = runMix(path, 1.0f, kLevelBlocks, kLevelSkip);
    const auto low = runMix(path, 0.7f, kLevelBlocks, kLevelSkip);

    ASSERT_GT(rmsOf(full), kAudible) << "la referencia (volumen 1,0) no suena: el test no mide nada";
    EXPECT_NEAR(dB(rmsOf(low), rmsOf(full)), -3.1, 0.1);
}

// AC-065.1.7 (f) — la toma que graba el looper en INPUT_FX es el bus ANTES del fader: grabada con el
// volumen de monitoreo en 0,7 es bit a bit la misma que con 1,0.
// Atrapa: el fader colocado antes del tap de grabación del looper (D22: la toma saldría −3,1 dB).
WMA_BOTH_PATHS(InputBusFader, AC_065_1_7_f_TheTakeIsRecordedBeforeTheFader) {
    SCOPED_TRACE(name(path));
    const auto atUnity = recordTakeInInputFx(path, 1.0f);
    ASSERT_GT(rmsOf(atUnity), kAudible) << "la toma no tiene señal: el test no mide nada";

    EXPECT_TRUE(bitIdentical(atUnity, recordTakeInInputFx(path, 0.7f)))
        << "la toma cambió con el volumen de monitoreo en 0,7: el fader quedó antes del tap";
}
