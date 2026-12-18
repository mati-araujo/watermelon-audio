/**
 * test_noise_ladder.cpp — MINI-071 commit 1 (D7, D8, D9): LA ESCALERA DE SNR y la linea de base de hoy.
 *
 * El instrumento vive en `support/NoiseLadder.h` (ver su cabecera). Aca:
 *   · los CONTROLES, que corren siempre y sin corpus: el escalon ∞ es el clip limpio bit a bit, el SNR
 *     sale contra la ventana del ataque, a 10 dB las metricas difieren de ∞, y el remuestreo de las tomas
 *     reales conserva nivel y zumbido;
 *   · la LINEA DE BASE en el subconjunto de la suite (6 clips × {∞, 30, 20, 10} dB, ruido blanco + 50 Hz),
 *     contra `tests/baseline/escalera-snr.tsv`. Se regenera con
 *     `WMA_NOISE_LADDER_BASELINE_UPDATE=1 bash scripts/run-cpp-tests.sh -R NoiseLadder` y su diff ES la
 *     revision;
 *   · la MEDICION COMPLETA (todos los clips × 3 ruidos × 5 escalones), fuera de la suite: corre solo con
 *     `WMA_NOISE_LADDER_FULL=<ruta.tsv>` y escribe ahi la tabla;
 *   · AC-M071.6, las tomas reales de sala: SKIPPED sin `WMA_ROOM_NOISE_DIR`, FAIL con un checksum malo.
 */

#include "support/Corpus.h"
#include "support/CorpusSweep.h"
#include "support/NoiseLadder.h"

#include <gtest/gtest.h>

#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

namespace wma_test {
namespace {

using namespace wma_test::ladder;

/// El subconjunto de la suite (D7): una cuerda grave, una aguda y una media de cada familia.
const char* const kSuiteClips[] = {
    "bajo-acustico_E1.wav", "bajo-fretless_G2.wav", "guitarra-limpia_E2.wav",
    "guitarra-acero_G3.wav", "guitarra-nylon_E4.wav", "ukelele_A4.wav",
};
constexpr double kSuiteSteps[] = {kSnrInfinite, 30.0, 20.0, 10.0};
constexpr double kFullSteps[] = {kSnrInfinite, 40.0, 30.0, 20.0, 10.0};

std::string baselinePath() { return std::string(WMA_ANALYSIS_GOLDEN_DIR) + "/../baseline/escalera-snr.tsv"; }

/// Semilla del ruido por clip: la misma para todos los escalones de ese clip (FNV-1a del nombre).
uint32_t seedFor(const std::string& name) {
    uint32_t h = 2166136261u;
    for (unsigned char c : name) h = (h ^ c) * 16777619u;
    return h != 0 ? h : 1u;
}

/// Un clip sintetico (cuerda de 4 parciales con caida exponencial, ataque en el frame 0) para los
/// controles que no pueden depender del corpus.
std::vector<float> syntheticPluck(int rate, double f0, double seconds, double amp) {
    std::vector<float> out(static_cast<size_t>(seconds * rate));
    for (size_t i = 0; i < out.size(); ++i) {
        const double t = static_cast<double>(i) / rate;
        double v = 0.0;
        for (int n = 1; n <= 4; ++n) v += (amp / n) * std::sin(2.0 * M_PI * f0 * n * t);
        out[i] = static_cast<float>(v * std::exp(-t / 1.5));
    }
    return out;
}

corpus::Entry syntheticEntry(double f0) { return corpus::Entry{"sintetico", f0, {}}; }

bool samePublications(const LadderRun& a, const LadderRun& b, std::string* why) {
    if (a.snaps.size() != b.snaps.size()) {
        *why = "publicaciones: " + std::to_string(a.snaps.size()) + " contra " + std::to_string(b.snaps.size());
        return false;
    }
    for (size_t i = 0; i < a.snaps.size(); ++i) {
        if (a.pubs[i].pos != b.pubs[i].pos ||
            std::memcmp(a.snaps[i].data(), b.snaps[i].data(), sizeof(float) * a.snaps[i].size()) != 0) {
            *why = "la publicacion " + std::to_string(i) + " difiere";
            return false;
        }
    }
    return true;
}

// --- controles (siempre corren) ------------------------------------------------------------------------

TEST(NoiseLadder, TheInfiniteStepIsTheCleanClipBitForBit) {
    // Control de D7: con ganancia 0 el mezclador no puede cambiar nada. Si cambiara, la escalera mediria
    // al mezclador. Mutante: sumar el ruido sin la ganancia (o con un piso de ganancia) ⇒ difiere.
    constexpr int rate = 44100;
    const double f0 = 110.0;
    const std::vector<float> clip = syntheticPluck(rate, f0, 4.0, 0.2);
    const corpus::Entry e = syntheticEntry(f0);
    const LadderCell inf = runCell(clip, rate, 0, e, Noise::kWhiteHum, kSnrInfinite, 7u);

    const int64_t pre = static_cast<int64_t>(std::llround(kPrerollSeconds * rate));
    std::vector<float> clean(static_cast<size_t>(pre), 0.0f);
    clean.insert(clean.end(), clip.begin(), clip.end());
    const LadderRun ref = feedLadder(clean, rate, f0, {}, pre);

    ASSERT_GT(ref.pubs.size(), 0u) << "el motor no publico nada: el control no mide";
    std::string why;
    EXPECT_TRUE(samePublications(inf.run, ref, &why)) << why;
    EXPECT_EQ(inf.noiseRms, 0.0);
    // Y el motor midio algo en el limpio: sin convergidas el control seria vacio.
    EXPECT_GT(inf.run.converged, 0);
}

TEST(NoiseLadder, TheSnrIsMeasuredAgainstTheAttackWindow) {
    // D7: el SNR es el rms del clip limpio en [t0, t0 + 1 s] contra el del ruido, no el del archivo.
    constexpr int rate = 44100;
    std::vector<float> clip(static_cast<size_t>(3 * rate), 0.0f);
    const int64_t t0 = rate / 2;   // medio segundo de silencio, despues 1 s a rms 0,1 y despues silencio
    for (int64_t i = t0; i < t0 + rate; ++i) clip[static_cast<size_t>(i)] = (i % 2 == 0) ? 0.1f : -0.1f;
    const std::vector<double> n = unitNoise(Noise::kWhite, static_cast<int>(clip.size() + 4 * rate), rate, 3u);
    const LadderTake t = buildTake(clip, rate, t0, 20.0, n);
    EXPECT_NEAR(t.noiseRms, 0.01, 1e-9) << "20 dB contra rms 0,1 en la ventana del ataque es ruido a 0,01";
    EXPECT_EQ(t.t0, static_cast<int64_t>(std::llround(kPrerollSeconds * rate)) + t0);
    // El ruido generado esta a rms 1 de verdad (medido, no supuesto).
    double acc = 0.0;
    for (double v : n) acc += v * v;
    EXPECT_NEAR(std::sqrt(acc / n.size()), 1.0, 1e-12);
}

TEST(NoiseLadder, TenDecibelsIsNotInfinity) {
    // Control de D8: si a 10 dB las metricas fueran las de ∞, el ruido no estaria entrando.
    constexpr int rate = 44100;
    const double f0 = 110.0;
    const std::vector<float> clip = syntheticPluck(rate, f0, 4.0, 0.2);
    const corpus::Entry e = syntheticEntry(f0);
    const LadderCell inf = runCell(clip, rate, 0, e, Noise::kWhiteHum, kSnrInfinite, 7u);
    const LadderCell ten = runCell(clip, rate, 0, e, Noise::kWhiteHum, 10.0, 7u);
    EXPECT_GT(ten.noiseRms, 0.0);
    std::string why;
    EXPECT_FALSE(samePublications(inf.run, ten.run, &why)) << cellTsv(inf) << "\n" << cellTsv(ten);
    // Y la diferencia llega a las metricas, no solo a los bits: el error de CONVERGED o el tiempo cambian.
    EXPECT_TRUE(inf.run.convMaxErrCents != ten.run.convMaxErrCents || inf.run.tConvSec != ten.run.tConvSec ||
                inf.run.converged != ten.run.converged)
        << cellTsv(inf) << "\n" << cellTsv(ten);
}

TEST(NoiseLadder, TheResamplerKeepsLevelAndHum) {
    // Control de D7 para las tomas reales a 48 kHz: rms dentro de 0,1 dB y el zumbido en 50 Hz.
    // Rosa + zumbido: una sala real casi no tiene energia arriba de 20 kHz (el blanco perderia ~0,8 dB
    // por el corte del antialias, y eso no es un defecto del remuestreo). Mutantes: sin normalizar los
    // taps (nivel), o con la razon invertida (el tono se va a 54 Hz).
    const int from = 48000, to = 44100;
    std::vector<double> x = unitNoise(Noise::kPink, 4 * from, from, 11u);
    const double humAmp = 0.5;
    for (size_t i = 0; i < x.size(); ++i) x[i] += humAmp * std::sin(2.0 * M_PI * 50.0 * static_cast<double>(i) / from);
    const std::vector<double> y = resampleSinc(x, from, to);
    ASSERT_NEAR(static_cast<double>(y.size()), 4.0 * to, 2.0);
    auto rms = [](const std::vector<double>& v, size_t skip) {
        double acc = 0.0;
        for (size_t i = skip; i < v.size() - skip; ++i) acc += v[i] * v[i];
        return std::sqrt(acc / static_cast<double>(v.size() - 2 * skip));
    };
    const double dB = 20.0 * std::log10(rms(y, 64) / rms(x, 64));
    EXPECT_LE(std::fabs(dB), 0.1) << "el remuestreo cambio el nivel " << dB << " dB";
    // Contra el tono ANTES del remuestreo, no contra `humAmp`: el rosa tambien deja energia en el bin de
    // 50 Hz (medido: +0,23 dB sobre la amplitud nominal), y eso no es del remuestreo.
    const double a50 = toneAmplitude(y, to, 50.0);
    EXPECT_NEAR(20.0 * std::log10(a50 / toneAmplitude(x, from, 50.0)), 0.0, 0.1) << "el zumbido no quedo en 50 Hz";
    EXPECT_LT(toneAmplitude(y, to, 54.4), 0.1 * humAmp) << "el tono se corrio (razon invertida)";
}

// --- la linea de base de hoy (corpus) ----------------------------------------------------------------

std::vector<LadderCell> runSuiteSubset(const std::string& dir) {
    std::vector<LadderCell> cells;
    std::map<std::string, corpus::Entry> byName;
    for (const corpus::Entry& e : corpus::entriesOf(corpus::manifestPath())) byName[e.name] = e;
    for (const char* name : kSuiteClips) {
        const auto it = byName.find(name);
        if (it == byName.end()) {
            ADD_FAILURE() << "el manifiesto no declara " << name;
            continue;
        }
        std::vector<float> mono;
        int rate = 0;
        int64_t t0 = 0;
        if (!loadClip(dir, name, &mono, &rate, &t0)) {
            ADD_FAILURE() << "no se pudo leer " << name << " o su ataque del oraculo";
            continue;
        }
        for (double snr : kSuiteSteps)
            cells.push_back(runCell(mono, rate, t0, it->second, Noise::kWhiteHum, snr, seedFor(name)));
    }
    return cells;
}

TEST(NoiseLadder, TodaysEngineMatchesItsBaseline) {
    // D9, commit 1: la linea de base del motor de HOY, commiteada antes de la compuerta. Aca la
    // comparacion es EXACTA: es la red que dice que este commit no cambio el motor.
    const std::string dir = corpus::defaultCorpusDir();
    const corpus::State state = corpus::stateOf(dir, corpus::manifestPath());
    if (!corpus::shouldRunRobustness(state)) GTEST_SKIP() << "corpus " << corpus::describe(state) << " en " << dir;

    const std::vector<LadderCell> cells = runSuiteSubset(dir);
    ASSERT_EQ(cells.size(), std::size(kSuiteClips) * std::size(kSuiteSteps));

    if (std::getenv("WMA_NOISE_LADDER_BASELINE_UPDATE") != nullptr) {
        std::FILE* f = std::fopen(baselinePath().c_str(), "wb");
        ASSERT_NE(f, nullptr) << baselinePath();
        std::fprintf(f, "# MINI-071 commit 1: la escalera de SNR sobre el motor de hoy (96ad636), ruido blanco + 50 Hz.\n");
        std::fprintf(f, "# Regenerar: WMA_NOISE_LADDER_BASELINE_UPDATE=1 bash scripts/run-cpp-tests.sh -R NoiseLadder\n");
        std::fprintf(f, "%s\n", cellTsvHeader().c_str());
        for (const LadderCell& c : cells) std::fprintf(f, "%s\n", cellTsv(c).c_str());
        std::fclose(f);
        GTEST_SKIP() << "linea de base reescrita en " << baselinePath() << ": el diff es la revision";
    }

    std::FILE* f = std::fopen(baselinePath().c_str(), "rb");
    ASSERT_NE(f, nullptr) << "falta " << baselinePath();
    std::vector<std::string> want;
    char line[2048];
    while (std::fgets(line, sizeof(line), f) != nullptr) {
        if (line[0] == '#' || std::string(line).rfind("clip\t", 0) == 0) continue;
        std::string l(line);
        while (!l.empty() && (l.back() == '\n' || l.back() == '\r')) l.pop_back();
        if (!l.empty()) want.push_back(l);
    }
    std::fclose(f);
    ASSERT_EQ(want.size(), cells.size());
    for (size_t i = 0; i < cells.size(); ++i) {
        std::printf("  [MINI-071] %s\n", cellTsv(cells[i]).c_str());
        EXPECT_EQ(cellTsv(cells[i]), want[i]);
    }
}

// --- la medicion completa (fuera de la suite) ------------------------------------------------------

TEST(NoiseLadder, FullMeasurement) {
    const char* out = std::getenv("WMA_NOISE_LADDER_FULL");
    if (out == nullptr) GTEST_SKIP() << "medicion completa: correr con WMA_NOISE_LADDER_FULL=<ruta.tsv>";
    const std::string dir = corpus::defaultCorpusDir();
    const corpus::State state = corpus::stateOf(dir, corpus::manifestPath());
    ASSERT_TRUE(corpus::shouldRunRobustness(state)) << "corpus " << corpus::describe(state);
    std::FILE* f = std::fopen(out, "wb");
    ASSERT_NE(f, nullptr) << out;
    std::fprintf(f, "%s\n", cellTsvHeader().c_str());
    for (const corpus::Entry& e : corpus::entriesOf(corpus::manifestPath())) {
        std::vector<float> mono;
        int rate = 0;
        int64_t t0 = 0;
        if (!loadClip(dir, e.name, &mono, &rate, &t0)) {
            std::fprintf(f, "# %s: sin WAV o sin ataque del oraculo\n", e.name.c_str());
            continue;
        }
        for (Noise n : {Noise::kWhite, Noise::kWhiteHum, Noise::kPink})
            for (double snr : kFullSteps) {
                const LadderCell c = runCell(mono, rate, t0, e, n, snr, seedFor(e.name));
                std::fprintf(f, "%s\n", cellTsv(c).c_str());
                std::fflush(f);
            }
    }
    std::fclose(f);
}

// --- AC-M071.6: las tomas reales de sala ------------------------------------------------------------

TEST(NoiseLadder, RealRoomNoiseTakes) {
    const corpus::State state = roomNoiseState();
    if (state == corpus::State::kAbsent)
        GTEST_SKIP() << "AC-M071.6: sin tomas de sala (WMA_ROOM_NOISE_DIR + " << roomNoiseManifestPath() << ")";
    ASSERT_EQ(state, corpus::State::kVerified) << "tomas de sala: " << corpus::describe(state);
    // Con tomas verificadas: cada toma, llevada al rate del clip y a rms 1, reemplaza al sintetico en el
    // subconjunto de la suite, y se exige lo de AC-M071.4 (ningun tick con cents sobre el ruido previo).
    const std::string cdir = corpus::defaultCorpusDir();
    ASSERT_TRUE(corpus::shouldRunRobustness(corpus::stateOf(cdir, corpus::manifestPath())));
    std::FILE* m = std::fopen(roomNoiseManifestPath().c_str(), "rb");
    ASSERT_NE(m, nullptr);
    char line[1024];
    std::vector<std::string> takes;
    while (std::fgets(line, sizeof(line), m) != nullptr) {
        char name[512];
        if (line[0] != '#' && std::sscanf(line, "%511s", name) == 1) takes.push_back(name);
    }
    std::fclose(m);
    std::map<std::string, corpus::Entry> byName;
    for (const corpus::Entry& e : corpus::entriesOf(corpus::manifestPath())) byName[e.name] = e;
    for (const std::string& tk : takes) {
        const wav::WavData nd = wav::readWav((roomNoiseDir() + "/" + tk).c_str());
        ASSERT_GT(nd.numFrames, 0) << tk;
        const std::vector<float> nm = take::takeMonoOf(nd);
        for (const char* name : kSuiteClips) {
            std::vector<float> mono;
            int rate = 0;
            int64_t t0 = 0;
            ASSERT_TRUE(loadClip(cdir, name, &mono, &rate, &t0)) << name;
            std::vector<double> n(nm.begin(), nm.end());
            n = resampleSinc(n, nd.sampleRate, rate);
            const size_t need = mono.size() + static_cast<size_t>(kPrerollSeconds * rate);
            ASSERT_GE(n.size(), need) << tk << " es mas corta que la toma armada de " << name;
            double acc = 0.0;
            for (size_t i = 0; i < need; ++i) acc += n[i] * n[i];
            const double r = std::sqrt(acc / need);
            ASSERT_GT(r, 0.0) << tk << " es silencio digital";
            for (double& v : n) v /= r;
            for (double snr : {30.0, 20.0, 10.0}) {
                const LadderTake t = buildTake(mono, rate, t0, snr, n);
                LadderRun run = feedLadder(t.mixed, rate, byName[name].trueHz, byName[name].candidatesHz,
                                           static_cast<int64_t>(std::llround(kPrerollSeconds * rate)));
                scoreLadder(run, t, byName[name].trueHz);
                std::printf("  [MINI-071 AC-6] %s %s %.0f dB: previo_cents=%d ataques_previo=%d t_conv=%.3f err_max=%.3f\n",
                            tk.c_str(), name, snr, run.prerollWithCents, run.attacksInPreroll, run.tConvSec,
                            run.convMaxErrCents);
                EXPECT_EQ(run.prerollWithCents, 0) << tk << " " << name << " " << snr << " dB";
            }
        }
    }
}

}  // namespace
}  // namespace wma_test
