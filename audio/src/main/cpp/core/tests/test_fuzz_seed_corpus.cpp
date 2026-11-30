/**
 * @file test_fuzz_seed_corpus.cpp
 * @brief REQ-048 S3 (3.6, AC-048.5): el corpus semilla del fuzzer, por el camino del motor.
 *
 * El build genera el corpus con `scripts/gen-fuzz-seeds.py` y aca se re-ejecuta por el MISMO
 * camino que fuzzea `fuzz_tsf_load` (`tests/fuzz/EnginePath.h`), en la suite de host y bajo
 * los sanitizers. Sin esto, un cambio que deja de cargar las semillas, o que rompe el camino,
 * solo se ve cuando alguien dispara el workflow a mano.
 *
 * Hasta REQ-048 S4 no se salta al final de la muestra (`reachTheSampleEnd`): el render que
 * termina en la ultima muestra lee `input[fontSampleCount]` (defecto 4 del diseño), y S4
 * (tarea 4.2) lo prende como su test rojo. El fuzzer si salta.
 */

#include <gtest/gtest.h>

#include <algorithm>
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

#include "tests/fuzz/EnginePath.h"

namespace {

namespace fs = std::filesystem;

std::vector<std::string> filesStartingWith(const char* dir, const std::string& prefix) {
    std::vector<std::string> names;
    for (const auto& entry : fs::directory_iterator(dir)) {
        const std::string name = entry.path().filename().string();
        if (entry.is_regular_file() && name.rfind(prefix, 0) == 0) names.push_back(name);
    }
    std::sort(names.begin(), names.end());
    return names;
}

std::vector<uint8_t> readSeed(const std::string& name) {
    std::ifstream in(fs::path(WMA_FUZZ_SEED_DIR) / name, std::ios::binary);
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

wma::fuzz::EnginePathStats runSeed(const std::vector<uint8_t>& bytes) {
    wma::fuzz::EnginePathOptions options;
    options.reachTheSampleEnd = false;  // ver arriba: S4 lo prende
    return wma::fuzz::runEnginePath(bytes.data(), bytes.size(), options);
}

}  // namespace

// Bug que atrapa: un generador que deja de producir una semilla o produce una que ya no carga o
// no dispara ninguna voz. El fuzzer arrancaria sin llegar nunca al note-on ni al render, y sus
// "cero crashes" no dirian nada de ellos.
TEST(FuzzSeedCorpus, EveryLegitimateSeedLoadsAndStartsVoices) {
    const std::vector<std::string> expected = {
        "legit_basic.sf2",         "legit_loop.sf2",            "legit_sf3_eos_at_end.sf3",
        "legit_sf3_sine.sf3",      "legit_sf3_two_samples.sf3", "legit_smpo.sf3",
        "legit_zones_mods.sf2",
    };
    ASSERT_EQ(filesStartingWith(WMA_FUZZ_SEED_DIR, "legit_"), expected);

    for (const std::string& name : expected) {
        const std::vector<uint8_t> bytes = readSeed(name);
        ASSERT_FALSE(bytes.empty()) << name;
        const wma::fuzz::EnginePathStats stats = runSeed(bytes);
        EXPECT_TRUE(stats.loaded) << name;
        EXPECT_GT(stats.noteOns, 0) << name;
        EXPECT_GE(stats.voicesStarted, stats.noteOns) << name << ": un note-on no arranco su region";
    }
}

// AC-048.5 — cada reproductor del corpus hostil es semilla y pasa por el camino del motor sin
// reportes de los sanitizers. Que cada uno se RECHAZA lo afirma `test_hostile_corpus.cpp`.
TEST(FuzzSeedCorpus, EveryHostileReproducerIsASeedAndSurvivesTheEnginePath) {
    const std::vector<std::string> seeds = filesStartingWith(WMA_FUZZ_SEED_DIR, "hostile_");
    // Cuenta contra el directorio versionado: un reproductor nuevo no puede quedar afuera.
    const size_t versioned = filesStartingWith(WMA_HOSTILE_TESTDATA_DIR, "stb_").size() +
                             filesStartingWith(WMA_HOSTILE_TESTDATA_DIR, "tsf_").size();
    ASSERT_GT(versioned, 0u);
    ASSERT_EQ(seeds.size(), versioned);

    for (const std::string& name : seeds) {
        const std::vector<uint8_t> bytes = readSeed(name);
        ASSERT_FALSE(bytes.empty()) << name;
        runSeed(bytes);
    }
}
