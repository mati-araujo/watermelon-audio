/**
 * test_soundfont_load.cpp
 *
 * El camino de ÉXITO de los tres cargadores de SoundFont — la deuda que quedó
 * abierta del bug 3 de WA-2.0. Hasta acá sólo estaban cubiertos los caminos
 * negativos (`test_c_api_synth.cpp`), y un loader que falla no configura
 * ninguna tasa: la tasa de salida sólo es observable después de una carga que
 * funcione, y para eso hacía falta un .sf2 de verdad.
 *
 * El fixture se genera en memoria — ver `support/MinimalSoundFont.h` para qué
 * exige `tsf_load` y por qué no se commitea un binario.
 *
 * ## Qué afirma esta suite, y qué NO
 *
 * Afirma que `SoundFontManager` **aplica la tasa que le pasan** por los tres
 * caminos (memoria, path, fd), y que esa tasa es la de SALIDA, distinta de la
 * del sample que viene en el `shdr` del archivo. Confundir esas dos es
 * exactamente el error que el bug 3 hacía fácil.
 *
 * NO afirma que `AudioEngine::loadSoundFont*` le pase `currentSampleRate()`.
 * Ese eslabón no es observable desde afuera: `SoundFontManager::getSampleRate()`
 * existe pero `AudioEngine` no expone el `SynthEngineDispatcher` que lo
 * contiene, y agregar un accesor cuyo único cliente sea este test es
 * precisamente lo que el encabezado de `test_c_api_synth.cpp` desaconseja. Se
 * deja dicho acá en vez de escribir una assertion que no lo cubra: hoy ese
 * eslabón lo sostienen la suite de `currentSampleRate()` y la revisión del
 * diff, y son tres líneas en `AudioEngine.cpp`.
 *
 * ## Actualización 2026-07-28 — mirar esas tres líneas destapó algo más grande
 *
 * La pregunta era si valía exponer la tasa para poder testear el eslabón. Al ir a
 * contestarla apareció que **la tasa del SoundFont se fijaba en la carga y nada la
 * volvía a tocar**: `tsf_set_output` tenía un único call site y `prepare()` no
 * llegaba hasta el manager. O sea que el eslabón sin observable no era el problema
 * — el problema era que *cualquier* divergencia posterior quedaba muda.
 *
 * **Arreglado el mismo día.** `SoundFontEngine::prepare()` ahora re-configura vía
 * `SoundFontManager::setOutputSampleRate()`, con la misma disciplina de swap que
 * la carga. Los tests viven en la sección "RE-RATE" de abajo, y el de
 * caracterización que documentaba el defecto se borró en vez de relajarse.
 *
 * ## Y renderizar por primera vez destapó un fixture inválido
 *
 * Esta suite cargaba y leía metadata; ninguno de sus tests había RENDERIZADO. El
 * primero que tocó una nota se llevó un `heap-buffer-overflow` de ASan en
 * `tsf_voice_render`. No era del motor: al fixture le faltaban los **46 sample
 * points en cero** que el spec de SF2 exige después de cada sample, y la
 * interpolación de tsf lee `pos + 1`. Se comprobó que no dependía del re-rate
 * —con la misma tasa, sin copia ni swap, desbordaba igual— y se arregló en
 * `support/MinimalSoundFont.h`, que además dejó de generar puro silencio.
 */

#include "support/MinimalSoundFont.h"
#include "support/SoundFontManagerTestAccess.h"
#include "support/TsfFontBuilder.h"
#include "tests/support/PathUtf8.h"
#include "tests/support/WindowsNotRun.h"

#include "engines/SoundFontEngine.h"
#include "engines/SoundFontManager.h"
#include "tsf.h"
#include "tsf_ext.h"

#include <gtest/gtest.h>

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <algorithm>
#include <atomic>
#include <thread>
#include <string>
#include <vector>

#include <atomic>
#include <cstddef>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iterator>

#if defined(_WIN32)
#include <fcntl.h>
#include <io.h>
#include <process.h>
#else
#include <fcntl.h>
#include <unistd.h>
#endif

namespace wma_test {
namespace {

/** La tasa que va en el `shdr` del archivo. Deliberadamente != a las de salida. */
constexpr uint32_t kSampleRateInFile = 22050;

/** Archivo temporal que se borra solo, con un prefijo opcional adelante. */
class TempSf2File {
public:
    explicit TempSf2File(const std::vector<uint8_t>& sf2, size_t prefixBytes = 0)
        : mOffset(prefixBytes) {
        static std::atomic<int> sCounter{0};
#if defined(_WIN32)
        const long long pid = _getpid();
#else
        const long long pid = getpid();
#endif
        mFsPath = std::filesystem::temp_directory_path() /
                  ("wma_sf2_" + std::to_string(pid) + "_" + std::to_string(sCounter.fetch_add(1)));
        mPath = pathUtf8(mFsPath);
        {
            std::ofstream out(mFsPath, std::ios::binary | std::ios::trunc);
            if (!out) return;
            if (prefixBytes > 0) {
                // Basura antes del .sf2: modela un asset embebido en un APK, que es
                // el caso real de loadFromFd en Android y el único que ejercita el
                // alineado de la región de mmap de punta a punta.
                const std::vector<char> junk(prefixBytes, static_cast<char>(0xAB));
                out.write(junk.data(), static_cast<std::streamsize>(junk.size()));
            }
            out.write(reinterpret_cast<const char*>(sf2.data()), static_cast<std::streamsize>(sf2.size()));
            if (!out) return;
        }
#if defined(_WIN32)
        mFd = ::_wopen(mFsPath.c_str(), _O_RDONLY | _O_BINARY);
#else
        mFd = ::open(mFsPath.c_str(), O_RDONLY);
#endif
    }

    ~TempSf2File() {
#if defined(_WIN32)
        if (mFd >= 0) ::_close(mFd);
#else
        if (mFd >= 0) ::close(mFd);
#endif
        std::error_code ec;
        if (!mFsPath.empty()) std::filesystem::remove(mFsPath, ec);
    }

    int fd() const { return mFd; }
    const char* path() const { return mPath.c_str(); }
    int64_t offset() const { return static_cast<int64_t>(mOffset); }

private:
    int mFd = -1;
    std::filesystem::path mFsPath;
    std::string mPath;
    size_t mOffset = 0;
};

class SoundFontLoadTest : public ::testing::Test {
protected:
    void SetUp() override {
        wma::setLogCallback([](wma::LogLevel, const char*, const char*) {});
        mSf2 = makeMinimalSoundFont(kSampleRateInFile);
    }
    void TearDown() override { wma::setLogCallback(nullptr); }

    std::vector<uint8_t> mSf2;
    SoundFontManager mManager;
};

// ===========================================================================
// El fixture, antes que nada
// ===========================================================================

TEST_F(SoundFontLoadTest, TheGeneratedFontIsActuallyLoadable) {
    // Si esto falla, todo lo de abajo es ruido: no estaría midiendo el
    // comportamiento del manager sino un archivo mal armado.
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));
    EXPECT_TRUE(mManager.isLoaded());
    EXPECT_EQ(mManager.getPresetCount(), 1);
}

// ===========================================================================
// La tasa de salida: lo que el bug 3 dejaba mal
// ===========================================================================

TEST_F(SoundFontLoadTest, LoadFromMemoryAppliesTheRateItIsGiven) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 44100));

    EXPECT_EQ(mManager.getSampleRate(), 44100);
}

TEST_F(SoundFontLoadTest, LoadFromPathAppliesTheRateItIsGiven) {
    TempSf2File file(mSf2);
    ASSERT_GE(file.fd(), 0);

    ASSERT_TRUE(mManager.loadFromPath(file.path(), 44100));

    EXPECT_EQ(mManager.getSampleRate(), 44100);
    EXPECT_EQ(mManager.getPresetCount(), 1);
}

TEST_F(SoundFontLoadTest, LoadFromFdAppliesTheRateItIsGiven) {
    WMA_WINDOWS_NOT_RUN("loadFromFd (fd + mmap de una sub-region) no existe en Windows: devuelve false por diseno");
#if !defined(_WIN32)
    // Offset deliberadamente NO alineado a página: es el caso que
    // computeSoundFontMmapRegion existe para resolver, y hasta ahora sólo
    // estaba cubierto como aritmética pura (test_soundfont_fd_region.cpp).
    // Acá se recorre entero, con un mmap real.
    TempSf2File file(mSf2, /*prefixBytes=*/1234);
    ASSERT_GE(file.fd(), 0);

    ASSERT_TRUE(mManager.loadFromFd(file.fd(), file.offset(),
                                    static_cast<int64_t>(mSf2.size()), 44100));

    EXPECT_EQ(mManager.getSampleRate(), 44100);
    EXPECT_EQ(mManager.getPresetCount(), 1);
#endif  // !_WIN32
}

/**
 * La que pincha la confusión del bug 3. `shdr.sampleRate` es la tasa a la que
 * se grabó el sample; la de `tsf_set_output` es a la que el motor renderiza.
 * Un cargador que copiara la primera en la segunda pasaría todos los tests de
 * arriba —cargan, tienen preset— y sonaría desafinado.
 */
TEST_F(SoundFontLoadTest, TheOutputRateIsNotTheSampleRateFromTheFile) {
    // 44100 y no 48000, y el motivo es una detección real: con 48000 este test
    // sobrevivía al mutante que hardcodea `tsf_set_output(..., 48000, ...)` —el
    // bug 3 exacto— porque el valor pedido y el hardcodeado coincidían. 48000 es
    // el default de medio mundo; usarlo en una assertion de "aplicó lo que le
    // pedí" es elegir el único número que no distingue.
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 44100));

    EXPECT_EQ(mManager.getSampleRate(), 44100);
    EXPECT_NE(mManager.getSampleRate(), static_cast<int32_t>(kSampleRateInFile));
}

/**
 * Recargar tiene que reconfigurar. Es el caso de un device que renegocia la
 * tasa sin reiniciar la app: si el segundo load conservara la tasa del primero,
 * el SoundFont quedaría a la tasa vieja — que es el bug 3 con otra ropa.
 */
TEST_F(SoundFontLoadTest, ReloadingAtANewRateReplacesTheOldOne) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));
    ASSERT_EQ(mManager.getSampleRate(), 48000);

    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 44100));

    EXPECT_EQ(mManager.getSampleRate(), 44100);
}

// ===========================================================================
// RE-RATE — el stream puede cambiar de tasa DESPUÉS de la carga
// ===========================================================================
//
// Hasta 2026-07-28 esta sección era un test de caracterización: `tsf_set_output()`
// se llamaba en un solo lugar (`configurAndSwap`, o sea sólo al cargar) y
// `SoundFontEngine::prepare()` no llegaba al manager, así que la tasa del
// SoundFont quedaba clavada en la de la carga. Si el stream abría o REABRÍA a
// otra tasa, el font quedaba desafinado en silencio — ni error, ni log.
//
// Los dos caminos que lo alcanzaban:
//
//  1. Cargar antes de arrancar. `AudioEngine::currentSampleRate()` cae a 48000 sin
//     stream abierto; en un equipo que después negocia 44100 el font renderiza a
//     48000 dentro de un stream de 44100 — ~1.5 semitonos alto, para siempre.
//  2. Reabrir el stream a otra tasa. `AudioEngine::start()` ya tiene el caso
//     explícito ("Device coerced sample rate X -> Y, re-configuring components"),
//     y en iOS pedir captura reabre la sesión, que con un manos libres Bluetooth
//     puede caer a HFP (16 kHz).
//
// Ahora `prepare()` sí re-configura, con la MISMA disciplina de swap que la carga:
// nunca se muta el `tsf` desde el que está renderizando el hilo de audio.

/** La tasa nueva llega al font por el mismo camino que usa el motor. */
TEST_F(SoundFontLoadTest, PreparingTheEngineAtANewRateReRatesTheFont) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));
    ASSERT_EQ(mManager.getSampleRate(), 48000);

    // Exactamente lo que hace el motor cuando el stream abre o reabre a otra tasa.
    SoundFontEngine engine;
    engine.setSoundFontManager(&mManager);
    engine.prepare(44100, 256);

    EXPECT_EQ(mManager.getSampleRate(), 44100);
}

/**
 * **El font se reemplaza, no se muta.**
 *
 * Es la mitad de seguridad del arreglo, y la única forma de verla desde afuera es
 * el puntero: `render()` toma `getActiveSF()` UNA vez por bloque, así que cambiar
 * de puntero entre bloques es seguro y escribirle encima al que el hilo de audio
 * está usando es una carrera. Si este test viera el mismo puntero con otra tasa,
 * el arreglo estaría mutando en vivo.
 */
TEST_F(SoundFontLoadTest, ReRatingSwapsTheFontInsteadOfMutatingTheLiveOne) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));
    tsf* before = mManager.getActiveSF();
    ASSERT_NE(before, nullptr);

    SoundFontEngine engine;
    engine.setSoundFontManager(&mManager);
    engine.prepare(44100, 256);

    EXPECT_NE(mManager.getActiveSF(), before)
        << "la tasa cambió sobre el mismo tsf: eso es mutar lo que el hilo de audio lee";
}

/**
 * **Preparar a la MISMA tasa no puede swapear.**
 *
 * No es una optimización: `prepare()` corre en cada `start()`, y todo swap tira las
 * voces que estuvieran sonando (el `tsf_copy` viene sin voces). Swapear cuando no
 * cambió nada convertiría cada arranque en un corte. El comentario de
 * `AudioEngine::start()` ya declara que reconfigurar es idempotente para tasas
 * iguales; esto lo sostiene.
 */
TEST_F(SoundFontLoadTest, PreparingAtTheSameRateIsANoOp) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));
    tsf* before = mManager.getActiveSF();

    SoundFontEngine engine;
    engine.setSoundFontManager(&mManager);
    engine.prepare(48000, 256);

    EXPECT_EQ(mManager.getActiveSF(), before) << "swapeó sin que la tasa cambiara";
    EXPECT_EQ(mManager.getSampleRate(), 48000);
}

/**
 * **El font re-rateado todavía SUENA.**
 *
 * `tsf_copy()` devuelve la copia con `voices = NULL` y `voiceNum = 0`: comparte
 * presets y muestras, pero no las voces. Un arreglo que se olvide de re-hacer
 * `tsf_set_max_voices()` deja un SoundFont que carga, reporta sus presets y la
 * tasa correcta... y renderiza silencio. Ninguno de los tests de arriba lo vería.
 *
 * Por eso acá se toca una nota y se mide que salga señal.
 */
TEST_F(SoundFontLoadTest, TheReRatedFontStillProducesAudio) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));

    SoundFontEngine engine;
    engine.setSoundFontManager(&mManager);
    engine.prepare(44100, 256);

    tsf* sf = mManager.getActiveSF();
    ASSERT_NE(sf, nullptr);
    ASSERT_EQ(tsf_get_presetcount(sf), 1) << "la copia perdió los presets";

    tsf_note_on(sf, 0, 60, 1.0f);

    std::vector<float> block(256 * 2, 0.0f);
    tsf_render_float(sf, block.data(), 256, 0);

    float peak = 0.0f;
    for (float s : block) peak = std::max(peak, std::fabs(s));
    EXPECT_GT(peak, 0.0f) << "el font re-rateado no renderiza: la copia se quedó sin voces";
}

/**
 * **Re-ratear MIENTRAS el hilo de audio renderiza.**
 *
 * Es el único test de esta suite que corre dos hilos, y existe porque la
 * afirmación "reemplaza en vez de mutar" es una afirmación de concurrencia: los
 * tests de puntero de arriba la miran desde un solo hilo y no pueden verla
 * fallar. El hilo lector hace exactamente lo que hace `SoundFontEngine::render()`
 * —`getActiveSF()` una vez, después renderiza con ese puntero— así que un
 * `tsf_set_output()` sobre el font vivo aparece acá como carrera sobre
 * `outSampleRate`, y un retiro mal hecho como use-after-free.
 *
 * **Vale poco sin sanitizers y mucho con ellos**: en una corrida normal esto casi
 * siempre pasa aunque haya una carrera. Los jobs `cpp-tests-asan` y
 * `cpp-tests-tsan` son los que le dan sentido.
 *
 * La cadencia es deliberadamente realista: se renderiza un bloque entre cambios
 * de tasa. En producción un cambio de tasa exige reabrir el stream, así que dos
 * seguidos dentro del mismo bloque de audio no ocurren.
 */
TEST_F(SoundFontLoadTest, ReRatingWhileTheAudioThreadRendersIsSafe) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));

    SoundFontEngine engine;
    engine.setSoundFontManager(&mManager);

    std::atomic<bool> stop{false};
    std::atomic<int> blocks{0};

    std::thread audio([&] {
        std::vector<float> buf(128 * 2, 0.0f);
        while (!stop.load(std::memory_order_acquire)) {
            // Igual que render(): adquirir con el hazard pointer, usar, soltar.
            // Usar `getActiveSF()` acá sería modelar mal el motor — y de hecho
            // fue así como este test destapó el use-after-free del esquema de
            // retiro viejo, en el TSan de Linux.
            const ActiveFont* font = mManager.acquireActiveFont();
            tsf* sf = font ? font->sf : nullptr;
            // MINI-066 D9: el engine lee la generacion bajo el mismo hazard; asi el TSan ve esa lectura tambien.
            if (sf && font->generation != 0) {
                tsf_render_float(sf, buf.data(), 128, 0);
                blocks.fetch_add(1, std::memory_order_relaxed);
            }
            mManager.releaseActive();
        }
    });

    // Esperar a que el lector esté de verdad adentro antes de empezar a swapear.
    while (blocks.load(std::memory_order_relaxed) < 10) { /* spin */ }

    for (int i = 0; i < 20; ++i) {
        engine.prepare(i % 2 == 0 ? 44100 : 48000, 128);
        const int seen = blocks.load(std::memory_order_relaxed);
        while (blocks.load(std::memory_order_relaxed) < seen + 2) { /* un bloque entero */ }
    }

    stop.store(true, std::memory_order_release);
    audio.join();

    EXPECT_TRUE(mManager.isLoaded());
    EXPECT_GT(blocks.load(std::memory_order_relaxed), 0);
}

/** Sin font cargado no hay nada que re-ratear, y no puede explotar. */
TEST_F(SoundFontLoadTest, PreparingWithNoFontLoadedIsHarmless) {
    SoundFontEngine engine;
    engine.setSoundFontManager(&mManager);

    engine.prepare(44100, 256);

    EXPECT_FALSE(mManager.isLoaded());
    EXPECT_EQ(mManager.getActiveSF(), nullptr);
}

}  // namespace

// ===========================================================================
// MINI-017 — el rango de teclas sale de las REGIONES, no del nombre
// ===========================================================================
//
// 🔴 EL DISEÑO DE ESTOS TESTS ES EL PUNTO, no las aserciones.
//
// Antes de MINI-017 el rango lo adivinaba `inferKeyRange` del NOMBRE del preset,
// con una cadena de `strstr`. Un fixture que declarara el rango que la heurística
// habría dado mediría **la heurística contra sí misma** y pasaría en verde con el
// defecto intacto — es lo que le pasaba al fixture del arnés de REQ-024
// ("Cello Uno" -> 36..84, que es exactamente lo que `strstr("cello")` devolvía).
//
// Por eso el fixture escribe un `keyRange` que **CONTRADICE** a la heurística: el
// preset se llama "Test Preset", que no matchea ninguna de sus diez ramas y caía
// en el fallback 21..108. Cualquier valor distinto de 21..108 separa las dos
// hipótesis de una.

TEST_F(SoundFontLoadTest, TheKeyRangeComesFromTheFileNotFromThePresetName) {
    // 40..70 no es lo que la heurística daba para "Test Preset" (21..108), ni el
    // default de región de tsf (0..127). Los tres son distinguibles entre sí.
    mSf2 = makeMinimalSoundFont(kSampleRateInFile, /*looping=*/false,
                                /*keyRangeLo=*/40, /*keyRangeHi=*/70);
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));

    int lo = -1, hi = -1;
    ASSERT_TRUE(mManager.getPresetKeyRange(0, lo, hi));
    EXPECT_EQ(lo, 40) << "el rango no salió del generador keyRange del archivo";
    EXPECT_EQ(hi, 70) << "el rango no salió del generador keyRange del archivo";
}

TEST_F(SoundFontLoadTest, ADifferentDeclaredRangeGivesADifferentAnswer) {
    // El gemelo obligatorio: sin él, un getter cableado a 40..70 pasa el test de
    // arriba. Dos rangos distintos sobre el MISMO nombre de preset es lo que
    // prueba que el nombre dejó de decidir.
    mSf2 = makeMinimalSoundFont(kSampleRateInFile, /*looping=*/false, 55, 103);
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));

    int lo = -1, hi = -1;
    ASSERT_TRUE(mManager.getPresetKeyRange(0, lo, hi));
    EXPECT_EQ(lo, 55);
    EXPECT_EQ(hi, 103);
}

TEST_F(SoundFontLoadTest, APresetWithoutADeclaredRangeReportsTheRegionDefault) {
    // Sin generador `keyRange`, la región de tsf nace en 0..127
    // (`tsf_region_clear`). Ése es el rango REAL de ese preset — toca todas las
    // teclas— y es lo que hay que publicar. La heurística devolvía 21..108, que
    // era una opinión sobre un archivo que no la pedía.
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));

    int lo = -1, hi = -1;
    ASSERT_TRUE(mManager.getPresetKeyRange(0, lo, hi));
    EXPECT_EQ(lo, 0);
    EXPECT_EQ(hi, 127);
    EXPECT_NE(lo, 21) << "21..108 es el fallback de la heurística: no debería poder salir más";
}

TEST_F(SoundFontLoadTest, AnOutOfRangePresetIndexIsStillRejected) {
    // El contrato de rechazo no se movió, y hay que decirlo: el cambio de fuente
    // no puede haber convertido un índice inválido en un dato.
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 48000));

    int lo = -1, hi = -1;
    EXPECT_FALSE(mManager.getPresetKeyRange(1, lo, hi));
    EXPECT_FALSE(mManager.getPresetKeyRange(-1, lo, hi));
    EXPECT_EQ(lo, -1) << "un rechazo no puede tocar los out-params";
    EXPECT_EQ(hi, -1);
}

// ===========================================================================
// REQ-048 S2 — un font hostil se rechaza y el anterior sigue sonando (AC-048.7)
// ===========================================================================

namespace {

/** Una nota de 512 frames desde silencio: el observable de "suena igual", bit a bit. */
std::vector<float> renderOneNote(tsf* sf) {
    tsf_reset(sf);
    tsf_note_on(sf, 0, 60, 1.0f);
    std::vector<float> out(512 * 2, 0.0f);
    tsf_render_float(sf, out.data(), 512, 0);
    tsf_reset(sf);
    return out;
}

/** Un archivo del corpus hostil (`testdata/hostile/`, artefactos del fuzzer de REQ-048 S0). */
std::vector<uint8_t> readHostile(const char* name) {
    std::ifstream in(std::string(WMA_HOSTILE_TESTDATA_DIR) + "/" + name, std::ios::binary);
    if (!in) return {};
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(in)), std::istreambuf_iterator<char>());
}

}  // namespace

/**
 * AC-048.7 — con un font cargado, uno hostil devuelve error y el anterior queda: el mismo puntero, la
 * misma tasa, los mismos presets, y la misma nota bit a bit. Por `loadFromPath` (el camino de
 * NoisyPad al importar o descargar) y por `loadFromMemory`, con dos artefactos de S0: uno que rechaza
 * la validación del hydra (#123) y uno que rechaza la decodificación del SF3 (F6), después de haber
 * empezado a armar el buffer de muestras.
 *
 * Bug que atrapa: un cargador que suelta o reconfigura el font vivo ANTES de saber si el nuevo
 * parsea (un `unload()` o un `tsf_set_output` adelantado), o que publica un font a medias. Y, bajo
 * ASan, el rechazo mismo: con el `tsf.h` de antes los dos archivos leen fuera del heap.
 */
TEST_F(SoundFontLoadTest, AHostileFontIsRejectedAndThePreviousOneKeepsPlaying) {
    ASSERT_TRUE(mManager.loadFromMemory(mSf2.data(), static_cast<int>(mSf2.size()), 44100));
    tsf* const before = mManager.getActiveSF();
    ASSERT_NE(before, nullptr);
    const std::vector<float> reference = renderOneNote(before);
    float peak = 0.0f;
    for (float s : reference) peak = std::max(peak, std::fabs(s));
    ASSERT_GT(peak, 0.0f) << "la nota de referencia es silencio: no distinguiría nada";

    for (const char* name : {"tsf_F10_tsf123_sampleid.sf2", "tsf_F6_ogg_end_past_smpl.sf3"}) {
        SCOPED_TRACE(name);
        const std::vector<uint8_t> hostile = readHostile(name);
        ASSERT_FALSE(hostile.empty()) << "falta " << name << " en " << WMA_HOSTILE_TESTDATA_DIR;
        TempSf2File file(hostile);
        ASSERT_GE(file.fd(), 0);

        EXPECT_FALSE(mManager.loadFromPath(file.path(), 48000));
        EXPECT_FALSE(mManager.loadFromMemory(hostile.data(), static_cast<int>(hostile.size()), 48000));

        ASSERT_TRUE(mManager.isLoaded()) << "el rechazo soltó el font vivo";
        EXPECT_EQ(mManager.getActiveSF(), before) << "el rechazo cambió el font vivo";
        EXPECT_EQ(mManager.getSampleRate(), 44100) << "el rechazo reconfiguró la tasa";
        EXPECT_EQ(mManager.getPresetCount(), 1);
        EXPECT_EQ(renderOneNote(mManager.getActiveSF()), reference) << "el font anterior ya no suena igual";
    }
}

// ===========================================================================
// REQ-048 S2 (tarea 2.2c) — el byte de relleno RIFF de un chunk impar
// ===========================================================================
//
// RIFF rellena con un byte en cero un chunk de largo impar, y tsf no lo saltaba: tras el chunk, el
// encabezado siguiente se leía corrido un byte y la carga se cortaba sin `pdta`. Así se rechazaba
// un `.sf3` legítimo cuya muestra Ogg medía un número impar de bytes (hallazgo de MINI-038, medido
// en REQ-048 S1). Un `.sf2` no puede tener un `smpl` impar, así que acá el chunk impar es un `JUNK`
// de 3 bytes: RIFF obliga a saltear los chunks que no se conocen, y el font que lo lleva es el
// mismo font. Lo que se afirma es eso: carga, y la nota sale bit a bit igual que sin el chunk.
// El caso real (un Ogg impar) vive con el control positivo del decoder (2.2d).

namespace {

uint32_t rd32(const std::vector<uint8_t>& v, size_t at) {
    return static_cast<uint32_t>(v[at]) | (static_cast<uint32_t>(v[at + 1]) << 8) |
           (static_cast<uint32_t>(v[at + 2]) << 16) | (static_cast<uint32_t>(v[at + 3]) << 24);
}
void wr32(std::vector<uint8_t>& v, size_t at, uint32_t x) {
    for (int i = 0; i < 4; ++i) v[at + i] = static_cast<uint8_t>(x >> (8 * i));
}

/** Offset del `LIST <type>` de primer nivel, o `npos`. */
size_t findList(const std::vector<uint8_t>& sf2, const char* type) {
    size_t at = 12;
    while (at + 12 <= sf2.size()) {
        const uint32_t size = rd32(sf2, at + 4);
        if (std::memcmp(&sf2[at], "LIST", 4) == 0 && std::memcmp(&sf2[at + 8], type, 4) == 0) return at;
        at += 8 + size + (size & 1);
    }
    return std::string::npos;
}

/** Un `JUNK` de 3 bytes, con su byte de relleno o (un escritor que no rellena) sin él. */
std::vector<uint8_t> oddJunkChunk(bool padded) {
    std::vector<uint8_t> c = {'J', 'U', 'N', 'K', 3, 0, 0, 0, 'a', 'b', 'c'};
    if (padded) c.push_back(0);
    return c;
}

/** Mete `chunk` en el `LIST <type>`, al principio (tras el tipo) o al final, y corrige los largos. */
std::vector<uint8_t> withChunkInList(std::vector<uint8_t> sf2, const char* type, bool atEnd,
                                     const std::vector<uint8_t>& chunk) {
    const size_t list = findList(sf2, type);
    if (list == std::string::npos) return {};
    const uint32_t listSize = rd32(sf2, list + 4);
    const size_t at = atEnd ? list + 8 + listSize : list + 12;
    sf2.insert(sf2.begin() + static_cast<std::ptrdiff_t>(at), chunk.begin(), chunk.end());
    wr32(sf2, list + 4, listSize + static_cast<uint32_t>(chunk.size()));
    wr32(sf2, 4, rd32(sf2, 4) + static_cast<uint32_t>(chunk.size()));
    return sf2;
}

/** Carga `sf2` y devuelve su nota, o vacío si no cargó. */
std::vector<float> loadAndRender(const std::vector<uint8_t>& sf2) {
    tsf* sf = tsf_load_memory(sf2.data(), static_cast<int>(sf2.size()));
    if (!sf) return {};
    tsf_set_output(sf, TSF_STEREO_INTERLEAVED, 44100, 0.0f);
    std::vector<float> out = renderOneNote(sf);
    tsf_close(sf);
    return out;
}

}  // namespace

/**
 * AC-048.4 (2.2c).
 * La forma de MINI-038: el chunk impar es el último del `LIST sdta`, y su relleno es el último byte
 * del LIST. Bug que atrapa: tsf que no consume el relleno, lee el `LIST pdta` corrido un byte y
 * devuelve NULL (rojo con el `tsf.h` de antes).
 */
TEST(SoundFontRiffPadding, AnOddChunkClosingSdtaWithItsPadByteLoadsTheSameFont) {
    const std::vector<uint8_t> plain = makeMinimalSoundFont();
    const std::vector<uint8_t> odd = withChunkInList(plain, "sdta", /*atEnd=*/true, oddJunkChunk(true));
    ASSERT_FALSE(odd.empty());
    const std::vector<float> reference = loadAndRender(plain);
    ASSERT_FALSE(reference.empty()) << "el font de base no carga: el fixture está mal";

    EXPECT_EQ(loadAndRender(odd), reference);
}

/**
 * AC-048.4 (2.2c).
 * El chunk impar con un hermano detrás: el primer chunk del `LIST pdta`, antes de `phdr`. Bug que
 * atrapa: tsf que lee el id del hermano empezando por el relleno (un 0, id inválido) y corta el
 * hydra; o un salto que se come un byte de más.
 */
TEST(SoundFontRiffPadding, AnOddChunkBeforeTheHydraWithItsPadByteLoadsTheSameFont) {
    const std::vector<uint8_t> plain = makeMinimalSoundFont();
    const std::vector<uint8_t> odd = withChunkInList(plain, "pdta", /*atEnd=*/false, oddJunkChunk(true));
    ASSERT_FALSE(odd.empty());
    const std::vector<float> reference = loadAndRender(plain);
    ASSERT_FALSE(reference.empty()) << "el font de base no carga: el fixture está mal";

    EXPECT_EQ(loadAndRender(odd), reference);
}

/**
 * AC-048.4 (2.2c).
 * Un escritor que NO rellena: el chunk impar cierra el `LIST sdta`, que queda impar y sin relleno,
 * y el `LIST pdta` viene pegado. Esto el `tsf.h` de antes lo cargaba (verde antes y después), y
 * tiene que seguir cargando. Bug que atrapa: un arreglo de 2.2c que salta un byte a ciegas tras todo
 * chunk impar, o que no mira si al padre le quedan bytes, y se come la `L` del `LIST` siguiente.
 */
TEST(SoundFontRiffPadding, AnOddChunkFromAWriterThatDoesNotPadStillLoadsTheSameFont) {
    const std::vector<uint8_t> plain = makeMinimalSoundFont();
    const std::vector<uint8_t> odd = withChunkInList(plain, "sdta", /*atEnd=*/true, oddJunkChunk(false));
    ASSERT_FALSE(odd.empty());
    ASSERT_EQ(rd32(odd, findList(odd, "sdta") + 4) % 2, 1u) << "el LIST sdta tiene que quedar impar";
    const std::vector<float> reference = loadAndRender(plain);
    ASSERT_FALSE(reference.empty()) << "el font de base no carga: el fixture está mal";

    EXPECT_EQ(loadAndRender(odd), reference);
}

// ===========================================================================
// MINI-064 — un font no se publica sin sus voces y sus canales reservados
// ===========================================================================
//
// Por PASOS CONTADOS con la sonda de reservas de tsf (REQ-048 S4), nunca por tiempo (REQ-002). D3: la reserva a
// fallar se numera desde P = las reservas de `tsf_load_memory` sobre los mismos bytes; en la carga por el manager,
// despues del parseo tsf solo reserva las voces (P + 1) y los canales (P + 2).

namespace {

constexpr int kReserveKey = 60;
constexpr int kOldRate = 44100;
constexpr int kNewRate = 48000;

enum class Via { Data, Path, Fd };

/// Desarma la sonda al salir: si la reserva k no se pidio, queda armada para el test siguiente.
struct ProbeDisarm {
    ~ProbeDisarm() { tsf_ext_probe_fail_at_reservation(0); }
};

size_t parseReservations(const std::vector<uint8_t>& bytes) {
    tsf_ext_probe_fail_at_reservation(0);
    tsf* parsed = tsf_load_memory(bytes.data(), static_cast<int>(bytes.size()));
    const size_t p = tsf_ext_probe_reservations();
    tsf_close(parsed);
    return p;
}

bool loadVia(SoundFontManager& manager, Via via, const std::vector<uint8_t>& bytes, const TempSf2File& file, int rate) {
    switch (via) {
        case Via::Data: return manager.loadFromMemory(bytes.data(), static_cast<int>(bytes.size()), rate);
        case Via::Path: return manager.loadFromPath(file.path(), rate);
        case Via::Fd: return manager.loadFromFd(file.fd(), file.offset(), static_cast<int64_t>(bytes.size()), rate);
    }
    return false;
}

/// AC-064.1 / .3 / .5 (carga): falla la reserva P + `afterParse` del font nuevo y la carga no publica nada.
void expectFailedReserveKeepsThePreviousFont(Via via, size_t afterParse, const char* what) {
    wma::setLogCallback([](wma::LogLevel, const char*, const char*) {});
    const std::vector<uint8_t> bytes = makeMinimalSoundFont(kSampleRateInFile);
    const TempSf2File file(bytes);
    SoundFontManager manager;
    ASSERT_TRUE(manager.loadFromMemory(bytes.data(), static_cast<int>(bytes.size()), kOldRate));
    tsf* const before = manager.getActiveSF();
    const int presets = manager.getPresetCount();
    const size_t p = parseReservations(bytes);
    ASSERT_GT(p, 0u);

    const long liveBefore = tsf_ext_probe_live_allocations();
    bool loaded = false;
    bool fired = false;
    {
        const ProbeDisarm disarm;
        tsf_ext_probe_fail_at_reservation(p + afterParse);
        loaded = loadVia(manager, via, bytes, file, kNewRate);
        fired = tsf_ext_probe_failure_fired() != 0;
    }
    EXPECT_TRUE(fired) << what << ": la carga pidio la reserva P + " << afterParse;
    EXPECT_FALSE(loaded) << what << ": una carga cuya reserva fallo devuelve error";
    EXPECT_EQ(manager.getActiveSF(), before) << what << ": el font anterior sigue activo (R-API-71)";
    EXPECT_EQ(manager.getSampleRate(), kOldRate) << what << ": la tasa sigue siendo la del font anterior";
    EXPECT_EQ(manager.getPresetCount(), presets) << what;
    EXPECT_EQ(tsf_ext_probe_live_allocations(), liveBefore) << what << ": el font rechazado no queda vivo (AC-064.3)";
    wma::setLogCallback(nullptr);
}

/// AC-064.2: con un font publicado, mas note-ons que voces no reservan nada.
void expectNoteOnsDoNotReserve(Via via) {
    wma::setLogCallback([](wma::LogLevel, const char*, const char*) {});
    const std::vector<uint8_t> bytes = makeMinimalSoundFont(kSampleRateInFile);
    const TempSf2File file(bytes);
    SoundFontManager manager;
    ASSERT_TRUE(loadVia(manager, via, bytes, file, kNewRate));
    tsf* sf = manager.getActiveSF();
    tsf_ext_probe_fail_at_reservation(0);
    for (int i = 0; i < SoundFontManager::kReservedVoices + 16; ++i) tsf_note_on(sf, 0, 20 + i, 0.8f);
    EXPECT_EQ(tsf_active_voice_count(sf), SoundFontManager::kReservedVoices) << "premisa: el pool se lleno";
    EXPECT_EQ(tsf_ext_probe_reservations(), 0u) << "un note-on sobre un font publicado no reserva voces";
    wma::setLogCallback(nullptr);
}

}  // namespace

// AC-064.1
TEST(AudioStateReserve, AC_064_1_AFailedVoiceReserveIsALoadFailureFromData) {
    expectFailedReserveKeepsThePreviousFont(Via::Data, 1, "data, voces");
}
// AC-064.1
TEST(AudioStateReserve, AC_064_1_AFailedVoiceReserveIsALoadFailureFromPath) {
    expectFailedReserveKeepsThePreviousFont(Via::Path, 1, "path, voces");
}
// AC-064.1
TEST(AudioStateReserve, AC_064_1_AFailedVoiceReserveIsALoadFailureFromFd) {
    WMA_WINDOWS_NOT_RUN("loadFromFd (fd + mmap de una sub-region) no existe en Windows: devuelve false por diseno");
    expectFailedReserveKeepsThePreviousFont(Via::Fd, 1, "fd, voces");
}

// AC-064.2
TEST(AudioStateReserve, AC_064_2_NoteOnsOnAPublishedFontNeverReserve) {
    expectNoteOnsDoNotReserve(Via::Data);
    expectNoteOnsDoNotReserve(Via::Path);
}

// AC-064.4
TEST(AudioStateReserve, AC_064_4_TheFirstRenderAfterLoadSwapAndReRateReservesNothing) {
    wma::setLogCallback([](wma::LogLevel, const char*, const char*) {});
    const std::vector<uint8_t> bytes = makeMinimalSoundFont(kSampleRateInFile, /*looping=*/true);  // la voz sigue viva al final del bloque
    SoundFontManager manager;
    ASSERT_TRUE(manager.loadFromMemory(bytes.data(), static_cast<int>(bytes.size()), kNewRate));
    SoundFontEngine engine;
    engine.setSoundFontManager(&manager);
    engine.prepare(kNewRate, 256);
    std::vector<float> stereo(512, 0.0f);

    const auto firstRenderReservations = [&](int touch) {
        engine.noteOn(touch, kReserveKey, 0.9f);
        tsf_ext_probe_fail_at_reservation(0);
        engine.render(stereo.data(), 256);
        const size_t reserved = tsf_ext_probe_reservations();
        EXPECT_GT(tsf_active_voice_count(manager.getActiveSF()), 0) << "premisa: el note-on en cola llego a tsf";
        return reserved;
    };
    EXPECT_EQ(firstRenderReservations(0), 0u) << "carga: el primer render no reserva canales ni voces";
    ASSERT_TRUE(manager.loadFromMemory(bytes.data(), static_cast<int>(bytes.size()), kNewRate));
    EXPECT_EQ(firstRenderReservations(1), 0u) << "swap";
    ASSERT_TRUE(manager.setOutputSampleRate(kOldRate));
    EXPECT_EQ(firstRenderReservations(2), 0u) << "re-rate";
    wma::setLogCallback(nullptr);
}

// AC-064.5
TEST(AudioStateReserve, AC_064_5_AFailedChannelReserveIsALoadFailureFromData) {
    expectFailedReserveKeepsThePreviousFont(Via::Data, 2, "data, canales");
}
// AC-064.5
TEST(AudioStateReserve, AC_064_5_AFailedChannelReserveIsALoadFailureFromPath) {
    expectFailedReserveKeepsThePreviousFont(Via::Path, 2, "path, canales");
}
// AC-064.5
TEST(AudioStateReserve, AC_064_5_AFailedChannelReserveIsALoadFailureFromFd) {
    WMA_WINDOWS_NOT_RUN("loadFromFd (fd + mmap de una sub-region) no existe en Windows: devuelve false por diseno");
    expectFailedReserveKeepsThePreviousFont(Via::Fd, 2, "fd, canales");
}

// Barre las reservas de tsf de un re-rate: cualquiera que falle deja el activo como estaba. Si el activo ya es una copia,
// cada intento pide struct, voces y canales: k = 1, 2, 3 rechazan. Si nunca se copio, `tsf_copy` reserva antes su
// `refCount`, que queda colgado del activo aunque el intento falle: k = 1 falla el refCount, k = 2 la struct (el
// refCount ya quedo) y k = 3 los canales. Las dos dan 3 con el arreglo y 2 sin el (sin canales que reservar).
void expectReRateSweep(bool activeIsACopy, int expectedRejections) {
    wma::setLogCallback([](wma::LogLevel, const char*, const char*) {});
    const long liveStart = tsf_ext_probe_live_allocations();
    {
        const std::vector<uint8_t> bytes = makeMinimalSoundFont(kSampleRateInFile);
        SoundFontManager manager;
        ASSERT_TRUE(manager.loadFromMemory(bytes.data(), static_cast<int>(bytes.size()), kNewRate));
        if (activeIsACopy) {
            ASSERT_TRUE(manager.setOutputSampleRate(kOldRate)) << "premisa: el activo pasa a ser una copia";
        }
        const int32_t rateBefore = manager.getSampleRate();
        const int32_t target = rateBefore == kNewRate ? kOldRate : kNewRate;
        tsf* const before = manager.getActiveSF();
        const int presets = manager.getPresetCount();
        int rejected = 0;
        bool completed = false;
        for (size_t k = 1; k <= 16 && !completed; ++k) {
            bool ok = false;
            bool fired = false;
            {
                const ProbeDisarm disarm;
                tsf_ext_probe_fail_at_reservation(k);
                ok = manager.setOutputSampleRate(target);
                fired = tsf_ext_probe_failure_fired() != 0;
            }
            if (!fired) {
                EXPECT_TRUE(ok) << "sin fallo inyectado el re-rate pasa";
                completed = true;
                break;
            }
            EXPECT_FALSE(ok) << "re-rate con la reserva " << k << " fallida";
            EXPECT_EQ(manager.getActiveSF(), before) << "reserva " << k;
            EXPECT_EQ(manager.getSampleRate(), rateBefore) << "reserva " << k;
            EXPECT_EQ(manager.getPresetCount(), presets) << "reserva " << k;
            ++rejected;
        }
        ASSERT_TRUE(completed);
        EXPECT_EQ(rejected, expectedRejections) << "el re-rate reserva voces y canales antes de publicar";
        manager.unload();
    }
    EXPECT_EQ(tsf_ext_probe_live_allocations(), liveStart) << "ningun re-rate fallido deja memoria de tsf perdida";
    wma::setLogCallback(nullptr);
}

// AC-064.5
TEST(AudioStateReserve, AC_064_5_AnyFailedReserveOfAReRateOfACopyKeepsTheActiveFont) {
    expectReRateSweep(/*activeIsACopy=*/true, 3);
}

// AC-064.5
TEST(AudioStateReserve, AC_064_5_AnyFailedReserveOfAFirstReRateKeepsTheActiveFont) {
    expectReRateSweep(/*activeIsACopy=*/false, 3);
}

// ===========================================================================
// MINI-066 — el engine reconoce un font nuevo aunque reuse la direccion
// ===========================================================================
//
// `SoundFontEngine::render` reconfigura los 16 canales (preset, volumen) cuando cambia el font. Si la identidad del
// font es su `tsf*`, un `tsf` nuevo que cae en la direccion de uno ya liberado (dos publicaciones sin render en el
// medio, o `unload` + renders en silencio + carga) pasa por el MISMO font: los canales quedan en el preset 0 de la
// reserva (R-MOT-56) en vez del elegido. Se afirma por el preset de cada canal despues de un render: por pasos, nunca
// por tiempo (REQ-002).

namespace {

constexpr int kChosenPreset = 1;  // != 0: el preset de la reserva de un font recien publicado
constexpr int kIdentityBlock = 256;

/** Dos presets sobre un mismo instrumento: asi el preset elegido existe de verdad. */
std::vector<uint8_t> makeTwoPresetFont() {
    namespace b = tsfb;
    b::FontDef def;
    def.presets.push_back({"A", 0, 0, {b::Zone{{b::instrument(0)}}}});
    def.presets.push_back({"B", 1, 0, {b::Zone{{b::instrument(0)}}}});
    def.instruments.push_back({"I", {b::Zone{{b::sampleId(0)}}}});
    b::SampleDef sample;
    sample.end = 64;
    def.samples.push_back(sample);
    return b::build(def, b::pcmRamp(64));
}

::testing::AssertionResult allChannelsIn(tsf* sf, int preset) {
    if (!sf) return ::testing::AssertionFailure() << "no hay font activo";
    for (int ch = 0; ch < SoundFontManager::kReservedChannels; ++ch) {
        const int got = tsf_channel_get_preset_index(sf, ch);
        if (got != preset) {
            return ::testing::AssertionFailure() << "el canal " << ch << " esta en el preset " << got
                                                 << ", no en el " << preset;
        }
    }
    return ::testing::AssertionSuccess();
}

struct QuietLog {
    QuietLog() { wma::setLogCallback([](wma::LogLevel, const char*, const char*) {}); }
    ~QuietLog() { wma::setLogCallback(nullptr); }
};

/** Un manager con el font de dos presets y un engine enganchado a el con el preset elegido. */
struct IdentityRig {
    QuietLog quiet;
    std::vector<uint8_t> bytes = makeTwoPresetFont();
    SoundFontManager manager;
    SoundFontEngine engine;
    std::vector<float> stereo = std::vector<float>(kIdentityBlock * 2, 0.0f);

    bool load(SoundFontManager& m) { return m.loadFromMemory(bytes.data(), static_cast<int>(bytes.size()), kNewRate); }
    bool load() { return load(manager); }
    void render() { engine.render(stereo.data(), kIdentityBlock); }

    /** Carga, engancha, elige el preset y renderiza un bloque: los canales quedan configurados. */
    ::testing::AssertionResult configure() {
        if (!load()) return ::testing::AssertionFailure() << "la carga fallo";
        if (tsf_get_presetcount(manager.getActiveSF()) != 2) {
            return ::testing::AssertionFailure() << "premisa: el font trae dos presets";
        }
        engine.setSoundFontManager(&manager);
        engine.prepare(kNewRate, kIdentityBlock);
        engine.setPreset(kChosenPreset);
        render();
        return allChannelsIn(manager.getActiveSF(), kChosenPreset);
    }
};

}  // namespace

// AC-066.1
TEST(FontIdentity, AC_066_1_AFontPublishedAtTheSameTsfAddressIsReconfigured) {
    IdentityRig r;
    ASSERT_TRUE(r.configure()) << "premisa: el primer render configuro el preset elegido";
    tsf* const before = r.manager.getActiveSF();
    const uint64_t generationBefore = SoundFontManagerTestAccess::activeGeneration(r.manager);

    ASSERT_TRUE(SoundFontManagerTestAccess::republishSameTsf(r.manager));
    ASSERT_GT(SoundFontManagerTestAccess::activeGeneration(r.manager), generationBefore) << "premisa: es otro font";
    tsf* const after = r.manager.getActiveSF();
    ASSERT_EQ(after, before) << "premisa: el font nuevo esta en la misma direccion de tsf (el ABA, D3)";
    ASSERT_TRUE(allChannelsIn(after, 0)) << "premisa: un font recien publicado trae sus canales en el preset 0";

    r.render();
    EXPECT_TRUE(allChannelsIn(after, kChosenPreset)) << "el primer render despues del swap configura el preset elegido";
}

// Guardas de contrato (D5): los caminos reales. Pueden estar verdes sin el arreglo, porque que el `tsf` nuevo caiga en
// una direccion liberada depende del allocator; el rojo-antes lo da AC-066.1.
// AC-066.2
TEST(FontIdentity, AC_066_2_ALoadAndAReRateWithoutARenderInBetweenEndInTheChosenPreset) {
    IdentityRig r;
    ASSERT_TRUE(r.configure());
    ASSERT_TRUE(r.load()) << "segunda carga, sin render: libera la primera";
    ASSERT_TRUE(r.manager.setOutputSampleRate(kOldRate)) << "re-rate, sin render: reserva despues de la liberacion";
    r.render();
    EXPECT_TRUE(allChannelsIn(r.manager.getActiveSF(), kChosenPreset));
}

// AC-066.2
TEST(FontIdentity, AC_066_2_UnloadSilentBlocksAndALoadEndInTheChosenPreset) {
    IdentityRig r;
    ASSERT_TRUE(r.configure());
    r.manager.unload();
    r.render();  // sin font: silencio
    ASSERT_TRUE(r.load());
    r.render();
    EXPECT_TRUE(allChannelsIn(r.manager.getActiveSF(), kChosenPreset));
}

// AC-066.3
TEST(FontIdentity, AC_066_3_EveryPublicationGetsANewNonZeroGenerationAndASameRatePrepareKeepsIt) {
    IdentityRig r;
    EXPECT_EQ(SoundFontManagerTestAccess::activeGeneration(r.manager), 0u) << "sin font no hay generacion";
    ASSERT_TRUE(r.load());
    const uint64_t loaded = SoundFontManagerTestAccess::activeGeneration(r.manager);
    EXPECT_GT(loaded, 0u) << "carga";
    ASSERT_TRUE(r.manager.setOutputSampleRate(kOldRate));
    const uint64_t reRated = SoundFontManagerTestAccess::activeGeneration(r.manager);
    EXPECT_GT(reRated, loaded) << "re-rate";
    ASSERT_TRUE(r.manager.setOutputSampleRate(kOldRate));
    EXPECT_EQ(SoundFontManagerTestAccess::activeGeneration(r.manager), reRated) << "la misma tasa no publica nada";
    ASSERT_TRUE(r.load());
    EXPECT_GT(SoundFontManagerTestAccess::activeGeneration(r.manager), reRated) << "otra carga";
}

// D7: la identidad es (manager, generacion). Sin el reset en `setSoundFontManager`, dos managers con la misma
// generacion pasarian por el mismo font.
// AC-066.4
TEST(FontIdentity, AC_066_4_AnEngineMovedToAnotherManagerReconfigures) {
    IdentityRig r;
    ASSERT_TRUE(r.configure());
    SoundFontManager other;
    ASSERT_TRUE(r.load(other));
    ASSERT_EQ(SoundFontManagerTestAccess::activeGeneration(other), SoundFontManagerTestAccess::activeGeneration(r.manager))
        << "premisa: los dos fonts tienen la misma generacion, asi la comparacion sola no distingue los managers";
    r.engine.setSoundFontManager(&other);
    r.render();
    EXPECT_TRUE(allChannelsIn(other.getActiveSF(), kChosenPreset));
}

}  // namespace wma_test
