/**
 * NoiseLadder.h — MINI-071 D7/D8. LA ESCALERA DE SNR: el afinador punteado sobre ruido de sala.
 *
 * QUE MIDE. Una toma armada a mano: `kPrerollSeconds` de ruido solo y despues el clip del corpus con el
 * MISMO ruido debajo (el ruido sigue sin cortes). Se pasa por `AnalysisRing` + `drainOnce()` en tandas de
 * `take::kTakeChunkFrames`, con el drenado de `TakeFeeder` (`drainTakeRing`): el camino del thread y del
 * puerto, nunca `OfflineAnalysis` (AC-015.3, un solo camino).
 *
 * EL SNR SE DEFINE CONTRA EL ATAQUE, NO CONTRA EL ARCHIVO (D7). Es el rms del clip LIMPIO en
 * [t0, t0 + 1 s] contra el rms del ruido, con t0 el ataque que da el ORACULO (`# ataque` del TSV corto),
 * nunca el motor. `addNoiseAtSnr` mide el clip entero, cola y silencio incluidos: un clip que decae rapido
 * quedaria con el ruido mas fuerte de lo que dice el escalon.
 *
 * EL ESCALON ∞ ES EL CONTROL. Con ganancia 0 el mezclador es `x + 0·n = x` bit a bit: la corrida tiene
 * que salir identica a la del clip sobre silencio digital (`ladderRun(..., kSnrInfinite)` contra
 * `cleanRun`). Si no, el instrumento mide al mezclador y no al motor.
 *
 * LAS METRICAS (D8), por tick, al estilo de mir_eval:
 *   · un tick es SONORO si el clip limpio tiene rms >= `kVoicedRms` en ese tick (el `kNoteFloor` del
 *     barrido): la verdad sale del clip, no de lo que el motor publico;
 *   · deteccion = ticks sonoros con cents / ticks sonoros; falsa alarma = ticks no sonoros con cents;
 *   · tiempo a `CONVERGED` = primera publicacion CONVERGED desde t0, en segundos;
 *   · error de `CONVERGED` = |cents absolutos contra el hz del manifiesto| (el objetivo de ESA publicacion,
 *     como en `TakeFeeder`); cobertura 2σ = fraccion de CONVERGED con |error| <= 2σ;
 *   · sustain util = ticks desde t0 hasta el ULTIMO tick con cents;
 *   · falsos ataques = los que el strobe conto sobre el ruido previo (`attacksDetected()` al cerrarlo).
 *
 * LOS RUIDOS. Sinteticos y deterministas: el blanco de `test_noise_control.cpp` (xorshift32 uniforme),
 * con o sin zumbido de red de 50 Hz y armonicos al nivel del ruido, y rosa (filtro de Kellet, el de
 * `test_silence_gate.cpp`). Las tomas reales de sala (MINI-070) entran por `roomNoiseState()`: sin
 * tomas SKIPPED, con un checksum que no coincide FAIL; si vienen a otro rate se llevan al del clip con
 * `resampleSinc`, que trae su propio control (`NoiseLadder.TheResamplerKeepsLevelAndHum`).
 */
#pragma once

#include "Corpus.h"
#include "CorpusSweep.h"
#include "LatchInstrument.h"
#include "TakeFeeder.h"

#include "../../AnalysisRing.h"
#include "../../AnalysisSnapshot.h"
#include "../../AnalysisThread.h"
#include "../../../looper/WavFile.h"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <map>
#include <string>
#include <vector>

namespace wma_test::ladder {

/// Ruido solo antes del clip (D7).
inline constexpr double kPrerollSeconds = 3.0;
/// La ventana del SNR desde el ataque del oraculo (D7).
inline constexpr double kSnrWindowSeconds = 1.0;
/// El escalon sin ruido: el control bit a bit.
inline constexpr double kSnrInfinite = std::numeric_limits<double>::infinity();
/// Un tick es sonoro si el clip limpio supera esto: el `kNoteFloor` del barrido (2× el piso del motor).
inline constexpr double kVoicedRms = static_cast<double>(wma_test::corpus::kNoteFloor);
/// El tick del motor (REQ-057): una publicacion cada 1024 frames.
inline constexpr int kTickFrames = 1024;

enum class Noise {
    kWhite,       ///< xorshift32 uniforme, el de `test_noise_control.cpp`
    kWhiteHum,    ///< el mismo, mas 50 Hz y armonicos 2..6 con caida 1/n al nivel del ruido
    kPink,        ///< 1/f (Kellet), el de `test_silence_gate.cpp`
};

inline const char* noiseName(Noise n) {
    switch (n) {
        case Noise::kWhite: return "blanco";
        case Noise::kWhiteHum: return "blanco+50Hz";
        case Noise::kPink: return "rosa";
    }
    return "?";
}

/// `frames` de ruido a rms 1 (medido sobre lo generado, no supuesto), determinista por `seed`.
inline std::vector<double> unitNoise(Noise kind, int frames, int rate, uint32_t seed) {
    std::vector<double> out(static_cast<size_t>(frames));
    uint32_t x = seed != 0 ? seed : 88172645u;
    double b0 = 0.0, b1 = 0.0, b2 = 0.0;
    for (int i = 0; i < frames; ++i) {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
        const double w = (static_cast<double>(x) / 4294967296.0) * 2.0 - 1.0;
        double v = w;
        if (kind == Noise::kPink) {
            b0 = 0.99765 * b0 + w * 0.0990460;
            b1 = 0.96300 * b1 + w * 0.2965164;
            b2 = 0.57000 * b2 + w * 1.0526913;
            v = (b0 + b1 + b2 + w * 0.1848) * 0.2;
        } else if (kind == Noise::kWhiteHum) {
            // Amplitud de la uniforme = √3·rms: el zumbido va al nivel del ruido, como en `roomNoise`.
            const double amp = 1.0 / std::sqrt(3.0);
            const double t = static_cast<double>(i) / static_cast<double>(rate);
            for (int n = 1; n <= 6; ++n) v += (amp / n) * std::sin(2.0 * M_PI * 50.0 * n * t);
        }
        out[static_cast<size_t>(i)] = v;
    }
    double acc = 0.0;
    for (double v : out) acc += v * v;
    const double rms = frames > 0 ? std::sqrt(acc / frames) : 0.0;
    if (rms > 0.0)
        for (double& v : out) v /= rms;
    return out;
}

/// rms de `mono[from, to)` (0 si vacio).
inline double rmsOf(const std::vector<float>& mono, int64_t from, int64_t to) {
    from = std::max<int64_t>(0, from);
    to = std::min<int64_t>(static_cast<int64_t>(mono.size()), to);
    if (to <= from) return 0.0;
    double acc = 0.0;
    for (int64_t i = from; i < to; ++i) acc += static_cast<double>(mono[static_cast<size_t>(i)]) * mono[static_cast<size_t>(i)];
    return std::sqrt(acc / static_cast<double>(to - from));
}

/// El primer `# ataque` del oraculo corto para `name`, en frames del archivo; −1 si no hay.
inline int64_t oracleAttackFrame(const std::string& oracleTsv, const std::string& name) {
    std::FILE* f = std::fopen(oracleTsv.c_str(), "rb");
    if (f == nullptr) return -1;
    char line[1024];
    int64_t out = -1;
    const std::string want = "# ataque " + name + " frame ";
    while (std::fgets(line, sizeof(line), f) != nullptr) {
        const std::string l(line);
        if (l.rfind(want, 0) != 0) continue;
        out = std::strtoll(l.c_str() + want.size(), nullptr, 10);
        break;
    }
    std::fclose(f);
    return out;
}

inline std::string oracleShortTsv() {
    return std::string(WMA_ANALYSIS_GOLDEN_DIR) + "/../corpus-v1-oraculo-corto.tsv";
}

/// Una toma de la escalera: el mono que ve el ring y donde cae el ataque.
struct LadderTake {
    int rate = 0;
    std::vector<float> clean;   ///< el clip limpio, con el silencio previo (la verdad de "sonoro")
    std::vector<float> mixed;   ///< lo que se alimenta
    int64_t t0 = 0;             ///< el ataque, en frames de la toma
    double noiseRms = 0.0;      ///< el rms del ruido que se sumo (0 en el escalon ∞)
};

/**
 * Arma la toma de `clipMono` (a `rate`) en el escalon `snrDb` con `noise` (a rms 1, al menos tan largo
 * como la toma). `clipT0` es el ataque del oraculo en frames del CLIP.
 */
inline LadderTake buildTake(const std::vector<float>& clipMono, int rate, int64_t clipT0, double snrDb,
                            const std::vector<double>& noise) {
    LadderTake t;
    t.rate = rate;
    const int64_t pre = static_cast<int64_t>(std::llround(kPrerollSeconds * rate));
    t.t0 = pre + clipT0;
    t.clean.assign(static_cast<size_t>(pre), 0.0f);
    t.clean.insert(t.clean.end(), clipMono.begin(), clipMono.end());
    const double sig = rmsOf(clipMono, clipT0, clipT0 + static_cast<int64_t>(std::llround(kSnrWindowSeconds * rate)));
    const double gain = std::isinf(snrDb) ? 0.0 : sig / std::pow(10.0, snrDb / 20.0);
    t.noiseRms = gain;
    t.mixed.resize(t.clean.size());
    for (size_t i = 0; i < t.clean.size(); ++i) {
        const double n = i < noise.size() ? noise[i] : 0.0;
        // Con gain 0 esto es `x + 0` en float: bit a bit el clip (el control del escalon ∞).
        t.mixed[i] = t.clean[i] + static_cast<float>(gain * n);
    }
    return t;
}

/// Lo que el motor mostro sobre una toma, y las metricas de D8.
struct LadderRun {
    std::vector<latch::Publication> pubs;
    std::vector<std::array<float, wma::analysis::kSnapshotValueCount>> snaps;
    int attacksInPreroll = 0;
    int attacksTotal = 0;

    int voicedTicks = 0;
    int voicedWithCents = 0;
    int unvoicedTicks = 0;
    int unvoicedWithCents = 0;
    int prerollWithCents = 0;
    double tConvSec = std::numeric_limits<double>::quiet_NaN();   ///< NaN: no convergio
    int converged = 0;
    double convMaxErrCents = 0.0;     ///< max |error| de las CONVERGED (0 si ninguna)
    double convMedianErrCents = std::numeric_limits<double>::quiet_NaN();
    int convWithin2Sigma = 0;
    int sustainTicks = 0;             ///< desde t0 hasta el ultimo tick con cents
};

/// Pasa `mono` por el motor como lo haria el thread: tandas de 256, drenado hasta vacio en cada una.
inline LadderRun feedLadder(const std::vector<float>& mono, int rate, double targetHz,
                            const std::vector<double>& candidates, int64_t prerollFrames) {
    LadderRun r;
    wma::analysis::AnalysisRing ring;
    wma::analysis::AnalysisSnapshot snapshot;
    wma::analysis::AnalysisThread analysis(ring, snapshot);
    ring.setCaptureRate(rate);
    analysis.setTargetHz(targetHz);
    analysis.setCandidates(candidates.empty() ? nullptr : candidates.data(), static_cast<int>(candidates.size()));
    // Objetivo y candidatos con el ring VACIO, como en produccion (REQ-057 D27).
    (void)analysis.drainOnce();

    take::TakeFeedRun sink;
    std::vector<float> st(static_cast<size_t>(take::kTakeChunkFrames) * 2);
    const int64_t frames = static_cast<int64_t>(mono.size());
    bool prerollClosed = prerollFrames <= 0;
    for (int64_t f = 0; f < frames;) {
        // La tanda que cruza el fin del ruido previo se parte ahi, para leer el conteo de ataques EXACTO.
        int64_t end = std::min<int64_t>(frames, f + take::kTakeChunkFrames);
        if (!prerollClosed && end > prerollFrames) end = prerollFrames;
        const int n = static_cast<int>(end - f);
        for (int i = 0; i < n; ++i) st[2 * i] = st[2 * i + 1] = mono[static_cast<size_t>(f + i)];
        ring.writeStereo(st.data(), n);
        take::drainTakeRing(ring, snapshot, analysis, &sink);
        f = end;
        if (!prerollClosed && f >= prerollFrames) {
            r.attacksInPreroll = analysis.strobe().attacksDetected();
            prerollClosed = true;
        }
    }
    r.attacksTotal = analysis.strobe().attacksDetected();
    r.pubs = std::move(sink.pubs);
    r.snaps = std::move(sink.snaps);
    return r;
}

/// Las metricas de D8 sobre una corrida ya alimentada.
inline void scoreLadder(LadderRun& r, const LadderTake& t, double trueHz) {
    std::vector<double> errs;
    int64_t lastCentsPos = -1;
    for (size_t i = 0; i < r.pubs.size(); ++i) {
        const latch::Publication& p = r.pubs[i];
        const bool hasCents = !std::isnan(r.snaps[i][wma::analysis::kSnapCents]);
        const bool voiced = rmsOf(t.clean, p.pos - kTickFrames, p.pos) >= kVoicedRms;
        if (voiced) {
            ++r.voicedTicks;
            if (hasCents) ++r.voicedWithCents;
        } else {
            ++r.unvoicedTicks;
            if (hasCents) ++r.unvoicedWithCents;
        }
        if (p.pos <= t.t0 && hasCents) ++r.prerollWithCents;
        if (p.pos > t.t0 && hasCents) lastCentsPos = p.pos;
        if (p.state == wma::analysis::kStateConverged && !std::isnan(p.hz) && p.pos > t.t0) {
            ++r.converged;
            const double err = 1200.0 * std::log2(p.hz / trueHz);
            errs.push_back(std::fabs(err));
            r.convMaxErrCents = std::max(r.convMaxErrCents, std::fabs(err));
            if (std::fabs(err) <= 2.0 * p.sigmaCents) ++r.convWithin2Sigma;
            if (std::isnan(r.tConvSec)) r.tConvSec = static_cast<double>(p.pos - t.t0) / t.rate;
        }
    }
    if (!errs.empty()) r.convMedianErrCents = latch::median(errs);
    r.sustainTicks = lastCentsPos < 0 ? 0 : static_cast<int>((lastCentsPos - t.t0 + kTickFrames - 1) / kTickFrames);
}

/// Una celda de la tabla: clip × ruido × escalon.
struct LadderCell {
    std::string clip;
    Noise noise = Noise::kWhiteHum;
    double snrDb = kSnrInfinite;
    double noiseRms = 0.0;
    LadderRun run;
};

/// El clip del corpus (la NOTA entera, cola incluida: el decaimiento sobre el ruido es parte de lo que se
/// mide) con su ataque del oraculo. false si falta el WAV o el ataque.
inline bool loadClip(const std::string& dir, const std::string& name, std::vector<float>* mono, int* rate,
                     int64_t* t0) {
    const wav::WavData data = wav::readWav((dir + "/" + name).c_str());
    if (data.numFrames <= 0 || data.sampleRate <= 0) return false;
    *mono = take::takeMonoOf(data);
    *rate = data.sampleRate;
    *t0 = oracleAttackFrame(oracleShortTsv(), name);
    return *t0 >= 0;
}

/// La corrida de una celda. `noiseSeed` fija el ruido (el mismo para todos los escalones de un clip).
inline LadderCell runCell(const std::vector<float>& clipMono, int rate, int64_t clipT0, const corpus::Entry& e,
                          Noise noise, double snrDb, uint32_t noiseSeed) {
    LadderCell c;
    c.clip = e.name;
    c.noise = noise;
    c.snrDb = snrDb;
    const int64_t pre = static_cast<int64_t>(std::llround(kPrerollSeconds * rate));
    const std::vector<double> n = unitNoise(noise, static_cast<int>(pre + static_cast<int64_t>(clipMono.size())), rate, noiseSeed);
    const LadderTake t = buildTake(clipMono, rate, clipT0, snrDb, n);
    c.noiseRms = t.noiseRms;
    c.run = feedLadder(t.mixed, rate, e.trueHz, e.candidatesHz, pre);
    scoreLadder(c.run, t, e.trueHz);
    return c;
}

/// Una fila TSV (la de la linea de base y la de la medicion completa).
inline std::string cellTsvHeader() {
    return "clip\truido\tsnr_db\truido_rms\tsonoros\tsonoros_cents\tno_sonoros\tno_sonoros_cents\tprevio_cents\t"
           "ataques_previo\tt_conv_s\tconvergidas\terr_max_c\terr_med_c\tdentro_2sigma\tsustain_ticks";
}

inline std::string fmtD(double v, const char* fmt) {
    if (std::isnan(v)) return "nan";
    if (std::isinf(v)) return v > 0 ? "inf" : "-inf";
    char b[64];
    std::snprintf(b, sizeof(b), fmt, v);
    return b;
}

inline std::string cellTsv(const LadderCell& c) {
    const LadderRun& r = c.run;
    char b[512];
    std::snprintf(b, sizeof(b), "%s\t%s\t%s\t%s\t%d\t%d\t%d\t%d\t%d\t%d\t%s\t%d\t%s\t%s\t%d\t%d", c.clip.c_str(),
                  noiseName(c.noise), fmtD(c.snrDb, "%.0f").c_str(), fmtD(c.noiseRms, "%.6g").c_str(), r.voicedTicks,
                  r.voicedWithCents, r.unvoicedTicks, r.unvoicedWithCents, r.prerollWithCents, r.attacksInPreroll,
                  fmtD(r.tConvSec, "%.4f").c_str(), r.converged, fmtD(r.convMaxErrCents, "%.4f").c_str(),
                  fmtD(r.convMedianErrCents, "%.4f").c_str(), r.convWithin2Sigma, r.sustainTicks);
    return b;
}

/// Una fila de la linea de base leida del TSV commiteado.
struct BaselineRow {
    int voicedWithCents = 0;
    int unvoicedWithCents = 0;
    int prerollWithCents = 0;
    int attacksInPreroll = 0;
    double tConvSec = std::numeric_limits<double>::quiet_NaN();
    int converged = 0;
    double convMaxErrCents = 0.0;
    int convWithin2Sigma = 0;
    int sustainTicks = 0;
};

inline std::string cellKey(const std::string& clip, const std::string& noise, const std::string& snr) {
    return clip + "|" + noise + "|" + snr;
}

/// La linea de base: clave `clip|ruido|snr` → fila. Vacio si no hay archivo.
inline std::map<std::string, BaselineRow> readBaseline(const std::string& path) {
    std::map<std::string, BaselineRow> out;
    std::FILE* f = std::fopen(path.c_str(), "rb");
    if (f == nullptr) return out;
    char line[2048];
    while (std::fgets(line, sizeof(line), f) != nullptr) {
        if (line[0] == '#' || line[0] == '\n' || std::string(line).rfind("clip\t", 0) == 0) continue;
        char clip[256], noise[64], snr[32], nrms[64], tconv[64], emax[64], emed[64];
        BaselineRow r;
        int voiced = 0, unvoiced = 0;
        if (std::sscanf(line, "%255s %63s %31s %63s %d %d %d %d %d %d %63s %d %63s %63s %d %d", clip, noise, snr, nrms,
                        &voiced, &r.voicedWithCents, &unvoiced, &r.unvoicedWithCents, &r.prerollWithCents,
                        &r.attacksInPreroll, tconv, &r.converged, emax, emed, &r.convWithin2Sigma, &r.sustainTicks) != 16)
            continue;
        r.tConvSec = std::strtod(tconv, nullptr);   // "nan" → NaN
        r.convMaxErrCents = std::strtod(emax, nullptr);
        out[cellKey(clip, noise, snr)] = r;
    }
    std::fclose(f);
    return out;
}

// --- tomas reales de sala (MINI-070, AC-M071.6) --------------------------------------------------------

/// El manifiesto de las tomas de sala: `nombre  sha256  descripcion`, al estilo de `corpus-manifest.txt`.
/// Las tomas pueden traer voces: van como asset de release privado con SHA y NUNCA se commitean (D10).
inline std::string roomNoiseManifestPath() {
    return std::string(WMA_ANALYSIS_GOLDEN_DIR) + "/../room-noise-manifest.txt";
}

/// El directorio de las tomas: `WMA_ROOM_NOISE_DIR`, o "" si no esta (entonces todo sale SKIPPED).
inline std::string roomNoiseDir() {
    const char* env = std::getenv("WMA_ROOM_NOISE_DIR");
    return env != nullptr ? std::string(env) : std::string();
}

/// La MISMA decision que el corpus (`Corpus.h`): ausente → SKIPPED, checksum que no coincide → FAIL.
inline corpus::State roomNoiseState() {
    const std::string dir = roomNoiseDir();
    if (dir.empty()) return corpus::State::kAbsent;
    return corpus::stateOf(dir, roomNoiseManifestPath());
}

/**
 * Remuestreo SOLO DE TEST (D7): sinc enventanado con Blackman, `kHalfTaps` a cada lado, con el corte en
 * 0,45·min(rates) para no aliasear al bajar. Lento (O(N·taps)) y exacto en nivel; lo prueba su control.
 */
inline std::vector<double> resampleSinc(const std::vector<double>& in, int fromRate, int toRate) {
    if (fromRate == toRate || in.empty()) return in;
    constexpr int kHalfTaps = 32;
    const double ratio = static_cast<double>(fromRate) / toRate;
    const double cutoff = 0.45 * std::min(fromRate, toRate) / static_cast<double>(fromRate);   // ciclos/muestra de entrada
    const size_t outN = static_cast<size_t>(std::floor(static_cast<double>(in.size()) / ratio));
    std::vector<double> out(outN);
    for (size_t j = 0; j < outN; ++j) {
        const double x = static_cast<double>(j) * ratio;
        const int64_t c = static_cast<int64_t>(std::floor(x));
        double acc = 0.0, norm = 0.0;
        for (int64_t k = c - kHalfTaps + 1; k <= c + kHalfTaps; ++k) {
            const double d = x - static_cast<double>(k);
            const double arg = 2.0 * cutoff * d;
            const double sinc = std::fabs(arg) < 1e-12 ? 1.0 : std::sin(M_PI * arg) / (M_PI * arg);
            const double u = (d + kHalfTaps) / (2.0 * kHalfTaps);   // 0..1
            const double win = (u <= 0.0 || u >= 1.0) ? 0.0
                             : 0.42 - 0.5 * std::cos(2.0 * M_PI * u) + 0.08 * std::cos(4.0 * M_PI * u);
            const double h = 2.0 * cutoff * sinc * win;
            norm += h;
            if (k >= 0 && k < static_cast<int64_t>(in.size())) acc += h * in[static_cast<size_t>(k)];
        }
        // Normalizar por la suma de los taps deja la ganancia en DC exactamente 1.
        out[j] = norm != 0.0 ? acc / norm : 0.0;
    }
    return out;
}

/// Amplitud del tono `hz` en `x` (Goertzel sobre todo el vector, con Hann), para el control del remuestreo.
inline double toneAmplitude(const std::vector<double>& x, int rate, double hz) {
    const size_t n = x.size();
    if (n < 2) return 0.0;
    const double w = 2.0 * M_PI * hz / rate;
    double q1 = 0.0, q2 = 0.0, wsum = 0.0;
    for (size_t i = 0; i < n; ++i) {
        const double win = 0.5 - 0.5 * std::cos(2.0 * M_PI * static_cast<double>(i) / static_cast<double>(n - 1));
        wsum += win;
        const double q0 = 2.0 * std::cos(w) * q1 - q2 + win * x[i];
        q2 = q1;
        q1 = q0;
    }
    const double re = q1 - q2 * std::cos(w), im = q2 * std::sin(w);
    return 2.0 * std::sqrt(re * re + im * im) / wsum;
}

}  // namespace wma_test::ladder
