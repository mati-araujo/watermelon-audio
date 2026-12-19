#include "InputNode.h"
#include "../platform/Logger.h"
#include "../platform/Platform.h"  // WD-1.2 — flushDenormalsRtSafe()

// The input *capture* path (opening a mic/line stream) lives behind
// watermelon_audio::INodeCaptureStream (backends/): Oboe on Android, nothing on
// iOS yet, a fake in the host suite. The rest of InputNode — DSP, gain, noise
// gate, level metering, the ring buffers — is portable and compiles everywhere.
#include "../backends/PlatformBackends.h"

#include <cmath>
#include <algorithm>
#include <cassert>
#include <cstring>
#include <chrono>
#include <thread>

// ===========================================================================
// GANCHOS DE TEST (WMA_TEST_HOOKS)
// ===========================================================================
//
// Los define UNICAMENTE `core/tests/CMakeLists.txt`. En el binario que shippea
// —Android e iOS— `WMA_TEST_HOOKS` no esta definido y todo esto compila a nada:
// ni una variable, ni una rama.
//
// POR QUE VIVEN EN EL ARCHIVO DE PRODUCCION Y NO EN UN DOBLE
// ----------------------------------------------------------
// Hasta hoy la suite de host sustituia este archivo entero por
// `support/test_input_node_stub.cpp`, asi que `InputNode.cpp` **no lo compilaba
// nadie fuera de Android e iOS**. Eso ya se cobro un bug: una llamada a
// `wma::platform::flushDenormalsRtSafe()` sin el include de `Platform.h` paso
// los 795 tests en verde —normal, ASan y TSan— y la agarro recien el build de
// iOS. Y el doble no era inerte: se lo habia extendido dos veces para poder
// observar cosas que desde afuera no se ven.
//
// Lo que se observa aca es exactamente eso, y nada mas:
//
//   1. EN QUE THREAD CORRE EL DESTRUCTOR. El contrato de WD-1.3 es que el nodo
//      se destruye en el thread de CONTROL y nunca en el de audio, y eso no es
//      observable desde afuera del destructor: para cuando el test podria
//      mirar, el objeto ya no existe.
//
//   2. UNA COMPUERTA que vuelve determinista la ventana de la carrera. El bug
//      de WD-1.3 necesita que el thread de audio este ADENTRO del callback, con
//      el nodo en uso, justo cuando el de control lo retira. Esa ventana dura
//      microsegundos: se probo con 40 retiros por corrida y 15 corridas, y el
//      codigo BUGGEADO paso siempre. `isMonitoringEnabled()` es el primer
//      metodo que el callback llama sobre el nodo (`AudioEngine.cpp`, en
//      `onAudioReady`), asi que bloquear ahi lo deja atrapado exactamente en el
//      estado que importa.
//
//   3. UNA PUERTA AL CAMINO DE OBOE, y esta si abre una rama (REQ-009 S3).
//      `processInputBlock` es el camino de captura de ANDROID, o sea la
//      plataforma principal del afinador, y su primer chequeo es
//      `mInputStreamRunning` — que en host no se puede poner en true por
//      ninguna via legitima: el unico que lo escribe es `startInputStream()`, y
//      sin Oboe ese metodo devuelve `false` antes de tocarlo.
//
//      Sin este gancho, el cable "el xrun del stream se vuelve una costura"
//      quedaria sin un solo test de host, verificado nada mas por leerlo. Eso es
//      exactamente lo que el hallazgo E de esta etapa costo: la plomeria de la
//      plataforma principal apuntando al lugar equivocado, verde y sin que nadie
//      lo pudiera ver. El gancho es mas barato que repetirlo.
//
//      Lo que simula es fiel —"hay un stream de captura corriendo"— y no cambia
//      ninguna otra decision del metodo.
//
//   4. UNA COMPUERTA EN EL CAMINO DE CAPTURA (REQ-012 S1). La de arriba retiene
//      al thread de SALIDA: vive en `isMonitoringEnabled()`, que es el primer
//      metodo que `onAudioReady` llama sobre el nodo. Para el quiesce de
//      `CaptureQuiesce` hace falta retener al OTRO thread RT, adentro de
//      `processInputBlock`, y ahi no llega ninguno de los ganchos que ya habia.
//
//      Va DESPUES de que el bloque se conto como en vuelo, y esa ubicacion es
//      parte de lo que deja probar: retenido ahi, el bloque ya es visible para
//      el que drena, que es exactamente la propiedad del protocolo.
//
// Los dos primeros no cambian comportamiento: uno registra, el otro espera a que
// el test lo suelte. El tercero SI, y por eso lleva su propia justificacion. El
// cuarto tampoco lo cambia: retiene, y nada mas.
#if defined(WMA_TEST_HOOKS)
#include <thread>

std::atomic<int> gInputNodeDtorCount{0};
std::atomic<std::thread::id> gInputNodeDtorThread{};
std::atomic<bool> gInputNodeHoldInCallback{false};
std::atomic<bool> gInputNodeIsInCallback{false};
std::atomic<bool> gInputNodeForceStreamRunning{false};
std::atomic<bool> gInputNodeHoldInCapture{false};
std::atomic<bool> gInputNodeIsInCapture{false};
#endif

#define LOG_TAG "InputNode"
#define LOGI(...) wma::logMessage(wma::LogLevel::INFO, LOG_TAG, __VA_ARGS__)
#define LOGW(...) wma::logMessage(wma::LogLevel::WARN, LOG_TAG, __VA_ARGS__)
#define LOGE(...) wma::logMessage(wma::LogLevel::ERROR, LOG_TAG, __VA_ARGS__)

namespace {

/**
 * RAII del contador de bloques de captura en vuelo (REQ-012 S1).
 *
 * Existe para que el descuento no dependa de acordarse en cada `return` de
 * `processInputBlock` — que hoy tiene tres y manana puede tener cuatro. El
 * `acquire` del alta y el `release` de la baja son los que ordenan esto contra
 * la compuerta que lee el thread de control.
 *
 * Dos operaciones atomicas por bloque y nada mas: es RT.
 */
struct InFlightGuard {
    std::atomic<int>& contador;

    explicit InFlightGuard(std::atomic<int>& c) noexcept : contador(c) {
        contador.fetch_add(1, std::memory_order_acquire);
    }
    ~InFlightGuard() noexcept { contador.fetch_sub(1, std::memory_order_release); }

    InFlightGuard(const InFlightGuard&) = delete;
    InFlightGuard& operator=(const InFlightGuard&) = delete;
};

}  // namespace

InputNode::InputNode()
    : mRingBuffer(48000 * 2 * RING_BUFFER_SECONDS)  // Initial size: 1 second stereo at 48kHz
    , mMonitoringBuffer(48000 * 2 * RING_BUFFER_SECONDS)  // Same size for monitoring
{
    mNumInputChannels = 0;  // No inputs from other nodes (this is a source)
    mNumOutputChannels = 2;
    // Los DOS buffers de trabajo, no uno. El constructor dimensionaba solo
    // `mTempBuffer` y dejaba `mMonitorTempBuffer` VACIO, asi que un nodo al que
    // se le da de comer antes de `prepare()` escribia en un buffer de tamano 0
    // en cuanto el volumen de monitoreo no fuera 1,0 — protegido nada mas que
    // por un `assert`, o sea por nada en release. Dimensionarlos juntos es lo
    // que hace que `clampToWorkBuffers()` mida algo coherente.
    mTempBuffer.resize(8192);
    mMonitorTempBuffer.resize(8192);
}

InputNode::~InputNode() {
    shutdownCapture();
#if defined(WMA_TEST_HOOKS)
    // WD-1.3 — ver la nota de los ganchos arriba. Va DESPUES de shutdownCapture()
    // para que el registro cubra la destruccion entera, no solo su comienzo.
    gInputNodeDtorThread.store(std::this_thread::get_id(), std::memory_order_release);
    gInputNodeDtorCount.fetch_add(1, std::memory_order_release);
#endif
}

void InputNode::prepare(int sampleRate, int maxBlockSize) {
    AudioNode::prepare(sampleRate, maxBlockSize);

    // Prepare DSP components
    mDCBlocker.prepare(sampleRate);
    mNoiseGate.prepare(sampleRate);
    mLevelMeter.prepare(sampleRate);

    // Resize ring buffers for 1 second of stereo audio
    mRingBuffer.resize(sampleRate * 2 * RING_BUFFER_SECONDS);
    mMonitoringBuffer.resize(sampleRate * 2 * RING_BUFFER_SECONDS);

    // Resize temp buffers
    mTempBuffer.resize(maxBlockSize * 2);
    mMonitorTempBuffer.resize(maxBlockSize * 2);

    LOGI("InputNode prepared: sampleRate=%d, maxBlockSize=%d", sampleRate, maxBlockSize);
}

void InputNode::reset() {
    AudioNode::reset();
    mRingBuffer.clear();
    mMonitoringBuffer.clear();
    mLevelMeter.reset();
    mNoiseGate.reset();
    mDCBlocker.reset();
}

bool InputNode::createInputStream() {
    if (!mCaptureStream) return false;
    if (!mCaptureStream->openCaptureStream(mInputSource.load())) return false;

    // Update latency with actual measurement
    updateLatency();
    LOGI("  Latency: %.1f ms", getInputLatencyMs());

    // Store actual sample rate for reference
    mSampleRate = mCaptureStream->captureStreamSampleRate();

    return true;
}

void InputNode::closeInputStream() {
    if (mCaptureStream && mCaptureStream->isCaptureStreamOpen()) {
        mCaptureStream->stopAndCloseCaptureStream();
    }
}

bool InputNode::startInputStream() {
    if (mInputStreamRunning.load()) {
        LOGI("Input stream already running");
        return true;
    }

    if (!mCaptureStream) {
        mCaptureStream = watermelon_audio::createNodeCaptureStream(*this);
        if (!mCaptureStream) {
            return false;  // No capture backend on this platform.
        }
    }

    if (!mCaptureStream->isCaptureStreamOpen()) {
        if (!createInputStream()) {
            return false;
        }
    }

    if (!mCaptureStream->startCaptureStream()) {
        return false;
    }

    mInputStreamRunning.store(true);
    // El stream SI sabe a que rate quedo, y es la fuente mas confiable que hay
    // para el camino de captura.
    setCaptureSampleRate(mCaptureStream->captureStreamSampleRate());
    LOGI("Input stream started");
    return true;
}

void InputNode::stopInputStream() {
    mInputStreamRunning.store(false);
    closeInputStream();
    mRingBuffer.clear();
    LOGI("Input stream stopped");
}

InputNode::CaptureAcquire InputNode::acquireCapture(CaptureOwner owner, bool openOwnStream) {
    std::lock_guard<std::mutex> lock(mCaptureMutex);
    mCaptureOwners |= static_cast<uint8_t>(owner);
    if (!openOwnStream) {
        return mInputStreamRunning.load() ? CaptureAcquire::AlreadyRunning
                                          : CaptureAcquire::NotRunning;
    }
    mOwnStreamOwners |= static_cast<uint8_t>(owner);
    if (mInputStreamRunning.load()) return CaptureAcquire::AlreadyRunning;
    return startInputStream() ? CaptureAcquire::Opened : CaptureAcquire::NotRunning;
}

void InputNode::releaseCapture(CaptureOwner owner) {
    std::lock_guard<std::mutex> lock(mCaptureMutex);
    const auto bit = static_cast<uint8_t>(owner);
    if ((mCaptureOwners & bit) == 0) return;
    mCaptureOwners = static_cast<uint8_t>(mCaptureOwners & ~bit);
    mOwnStreamOwners = static_cast<uint8_t>(mOwnStreamOwners & ~bit);
    if (mOwnStreamOwners == 0) closeOwnStreamIfAny();
}

void InputNode::shutdownCapture() {
    std::lock_guard<std::mutex> lock(mCaptureMutex);
    mCaptureOwners = 0;
    mOwnStreamOwners = 0;
    stopInputStream();
}

void InputNode::closeOwnStreamForExternalDelivery() {
    std::lock_guard<std::mutex> lock(mCaptureMutex);
    mOwnStreamOwners = 0;
    closeOwnStreamIfAny();
}

void InputNode::closeOwnStreamIfAny() {
    // `stopInputStream` limpia `mRingBuffer` (indices SPSC): sin stream propio ese ring lo
    // puede estar escribiendo `feedExternalInput` (USB), asi que no se llama en vacio.
    const bool ownStreamOpen = mCaptureStream && mCaptureStream->isCaptureStreamOpen();
    if (mInputStreamRunning.load() || ownStreamOpen) stopInputStream();
}

bool InputNode::isInputStreamRunning() const {
    return mInputStreamRunning.load();
}

bool InputNode::isOwnStreamDeliveringCaptures() const {
    bool corriendo = mInputStreamRunning.load();
#if defined(WMA_TEST_HOOKS)
    corriendo = corriendo || gInputNodeForceStreamRunning.load(std::memory_order_acquire);
#endif
    return corriendo;
}

namespace {

/// Toma de `InputNode::mInputDspBusy`: un `test_and_set` sin espera. `owned()` falso = el otro lado
/// esta escribiendo el DSP de entrada; el llamador saltea su bloque.
class DspTurn {
public:
    explicit DspTurn(std::atomic_flag& flag) noexcept
        : mFlag(flag), mOwned(!flag.test_and_set(std::memory_order_acquire)) {}
    ~DspTurn() {
        if (mOwned) mFlag.clear(std::memory_order_release);
    }
    DspTurn(const DspTurn&) = delete;
    DspTurn& operator=(const DspTurn&) = delete;
    bool owned() const noexcept { return mOwned; }

private:
    std::atomic_flag& mFlag;
    const bool mOwned;
};

}  // namespace

int InputNode::clampToWorkBuffers(int numFrames) {
    if (numFrames <= 0) return 0;
    const size_t needed = static_cast<size_t>(numFrames) * 2;
    const size_t room = std::min(mTempBuffer.size(), mMonitorTempBuffer.size());
    if (needed <= room) return numFrames;
    mFeedClampedBlocks.bump();  // WD-1.1 — era un LOGW incondicional
    return static_cast<int>(room / 2);
}

void InputNode::applyInputDsp(float* stereo, int numFrames) {
    const size_t numSamples = static_cast<size_t>(numFrames) * 2;
    // Ganancia de entrada
    const float gain = mInputGainLinear.load(std::memory_order_relaxed);
    if (std::abs(gain - 1.0f) > 0.001f) {
        for (size_t i = 0; i < numSamples; ++i) {
            stereo[i] *= gain;
        }
    }

    // DC blocking — el camino de entrada tiene el SUYO, distinto del que corre
    // sobre el bus del instrumento. Que sean dos no es redundancia: son dos
    // senales que llegan por caminos distintos.
    mDCBlocker.process(stereo, numFrames);

    if (mNoiseGateEnabled.load(std::memory_order_relaxed)) {
        mNoiseGate.process(stereo, numFrames);
    }

    // Medicion de nivel — publica atomicos que lee el thread de control
    // (getInputLevel / isNoiseGateOpen). WD-1.1: era ademas un log periodico.
    mLevelMeter.process(stereo, numFrames);
}

void InputNode::publishToAnalysisRing(const float* stereo, int numFrames) {
    // REQ-001 S1 (1.11) — el ring del afinador. Va DESPUES del DSP de entrada
    // (ganancia, DC blocker, gate) porque el afinador tiene que analizar lo
    // mismo que el usuario escucha, no la senal cruda del conversor.
    //
    // `writeStereo` es lock-free, no asigna y no loguea: la sobrecarga la cuenta
    // un `wma::RtCounter` adentro del ring, nunca un log. Y no depende del
    // monitoreo — se afina con el monitoreo apagado, que es el caso normal.
    if (auto* ring = mAnalysisRing.load(std::memory_order_acquire)) {
        // El rate va JUNTO con las muestras y no una sola vez al arrancar: un
        // cambio de configuracion de stream lo mueve en caliente, y un snapshot
        // que publique el rate viejo escala todo lo que mida. Ver
        // AnalysisRing::setCaptureRate().
        ring->setCaptureRate(mCaptureSampleRate.load(std::memory_order_relaxed));
        ring->writeStereo(stereo, numFrames);
    }
}

void InputNode::processCapturedBlock(float* stereo, int numFrames,
                                     wma::RtCounter& monitorOverflowCounter) {
    const size_t numSamples = static_cast<size_t>(numFrames) * 2;

    applyInputDsp(stereo, numFrames);

    // Ring de captura, para el grafo de audio.
    if (mRingBuffer.availableToWrite() >= numSamples) {
        mRingBuffer.write(stereo, numSamples);
    }

    publishToAnalysisRing(stereo, numFrames);

    // Ring de monitoreo.
    if (!mMonitoringEnabled.load(std::memory_order_relaxed)) {
        return;
    }
    // REQ-065 D17 — el ring lleva la entrada SECA (despues de ganancia, DC y compuerta): el
    // volumen de monitoreo es un fader del thread de salida (AudioEngine), no parte de la
    // senal. Escalarla aca hacia que la cadena de efectos viera la entrada ya bajada.
    if (mMonitoringBuffer.availableToWrite() >= numSamples) {
        mMonitoringBuffer.write(stereo, numSamples);
    } else {
        // WD-1.1 — era un LOGW, y los macros de este archivo NO son
        // condicionales: sobrevivia a release. Ademas un overflow de monitoring
        // se repite por bloque mientras dure, asi que el log realimentaba el
        // problema. El contador lo dice el llamador: cual camino descarto es
        // justo lo que hay que saber.
        monitorOverflowCounter.bump();
    }
}

// REQ-009 S3 (3.2b). El contrato entero esta en el KDoc de InputNode.h.
void InputNode::noteCaptureXRuns(int32_t xRunCount) noexcept {
    if (xRunCount < 0) {
        return;  // el backend no sabe contar xruns: no afirma nada, ni bueno ni malo
    }
    const int64_t previo =
        mLastCaptureXRuns.exchange(xRunCount, std::memory_order_relaxed);
    if (previo < 0) {
        return;  // primera observacion: siembra. No hay audio anterior con el que romper
    }
    if (previo != static_cast<int64_t>(xRunCount)) {
        reportCaptureDiscontinuity();
    }
}

bool InputNode::processInputBlock(float* audioData, int numFrames, int channelCount,
                                  int32_t xRunCount) {
    // WD-1.2 — este es el SEGUNDO thread RT del motor: en Android la captura
    // corre en su propio stream de Oboe, con su propio thread y su propio DSP.
    // FPCR/MXCSR son por thread, asi que setearlos en el thread de salida no
    // hace nada por este. `feedExternalInput` NO lo repite, y es correcto: a esa
    // la llama `AudioEngine::onAudioReady`, que ya flusheo en su propio thread.
    wma::platform::flushDenormalsRtSafe();

    if (!isOwnStreamDeliveringCaptures()) {
        return false;
    }

    // REQ-012 S1 — la compuerta. Contarse ANTES de consultarla, no al reves: ver
    // el protocolo en el KDoc de `CaptureQuiesce`. El guard hace el descuento en
    // todos los caminos de salida, incluidos los `return` de mas abajo.
    InFlightGuard enVuelo(mCaptureInFlight);
#if defined(WMA_TEST_HOOKS)
    // Ver la nota de los ganchos arriba, punto 4.
    if (gInputNodeHoldInCapture.load(std::memory_order_acquire)) {
        gInputNodeIsInCapture.store(true, std::memory_order_release);
        while (gInputNodeHoldInCapture.load(std::memory_order_acquire)) {
            std::this_thread::yield();
        }
        gInputNodeIsInCapture.store(false, std::memory_order_release);
    }
#endif
    if (mCaptureGateClosed.load(std::memory_order_acquire)) {
        // El control esta por re-configurar el nodo: este bloque no entra. Se
        // consumio sin incidente —de ahi el `true`—, pero se perdio, y por eso
        // se cuenta: es una discontinuidad para el que este integrando.
        mCaptureGatedBlocks.bump();
        return true;
    }

    // REQ-065 D33 — el callback entrega la entrada: este bloque no escribe nada (ni DSP, ni rings,
    // ni la costura de xruns, que tambien escribe el ring del afinador).
    if (mExternalInputDelivery.load(std::memory_order_acquire)) {
        mOwnStreamBlocksDropped.bump();
        return true;
    }
    // La ventana de la transicion: si el hilo de salida esta adentro del DSP, este bloque no entra.
    // Antes de tocar `mTempBuffer`, que `feedExternalInput` usa tambien.
    DspTurn turn(mInputDspBusy);
    if (!turn.owned()) {
        mOwnStreamBlocksDropped.bump();
        return true;
    }

    // REQ-009 S3 (3.2b) — ANTES de escribir nada en el ring del afinador: la
    // costura tiene que quedar estampada en la frontera entre el bloque anterior
    // y este, que es donde el xrun dejo el hueco.
    noteCaptureXRuns(xRunCount);

    numFrames = clampToWorkBuffers(numFrames);
    if (numFrames <= 0) {
        return true;
    }

    float* processBuffer = audioData;

    // Mono llega como un canal y sale como dos. Solo pasa por aca: el camino de
    // USB recibe estereo intercalado del backend.
    if (channelCount == 1) {
        for (int i = numFrames - 1; i >= 0; --i) {
            mTempBuffer[static_cast<size_t>(i) * 2] = audioData[i];
            mTempBuffer[static_cast<size_t>(i) * 2 + 1] = audioData[i];
        }
        processBuffer = mTempBuffer.data();
    } else if (channelCount == 2) {
        std::copy(audioData, audioData + static_cast<size_t>(numFrames) * 2,
                  mTempBuffer.begin());
        processBuffer = mTempBuffer.data();
    }

    processCapturedBlock(processBuffer, numFrames, mMonitorOverflowBlocks);
    return true;
}

void InputNode::process(AudioBuffer& inputBuffer, int numFrames) {
    if (!isActive()) {
        mBuffer.clear();
        return;
    }

    // Read from ring buffer to our internal interleaved temp buffer
    bool success = mRingBuffer.read(mTempBuffer.data(), numFrames * 2);

    if (!success) {
        // Underrun: ring buffer already filled with silence
        mBuffer.clear();
        return;
    }

    float* data = mTempBuffer.data();

    // DC Blocking
    mDCBlocker.process(data, numFrames);

    // Noise Gate (if enabled)
    if (mNoiseGateEnabled.load(std::memory_order_relaxed)) {
        mNoiseGate.process(data, numFrames);
    }

    // Level metering
    mLevelMeter.process(data, numFrames);

    // Copy to output buffer (de-interleave)
    mBuffer.copyFromInterleaved(data, numFrames);
}

void InputNode::setInputSource(InputSource source) {
    if (mInputSource.load() == source) return;

    // Bajo el mutex de la captura: el reinicio no puede intercalarse con un acquire/release
    // de otro dueño. Los dueños quedan como estaban.
    std::lock_guard<std::mutex> lock(mCaptureMutex);
    bool wasRunning = mInputStreamRunning.load();

    if (wasRunning) {
        stopInputStream();
    }

    mInputSource.store(source);

    if (wasRunning) {
        startInputStream();
    }

    LOGI("Input source changed to: %d", static_cast<int>(source));
}

InputSource InputNode::getInputSource() const {
    return mInputSource.load();
}

void InputNode::setInputGain(float gainDb) {
    mInputGainDb.store(gainDb, std::memory_order_relaxed);
    mInputGainLinear.store(std::pow(10.0f, gainDb / 20.0f), std::memory_order_relaxed);
}

float InputNode::getInputGain() const {
    return mInputGainDb.load(std::memory_order_relaxed);
}

void InputNode::setNoiseGateEnabled(bool enabled) {
    mNoiseGateEnabled.store(enabled, std::memory_order_relaxed);
}

bool InputNode::isNoiseGateEnabled() const {
    return mNoiseGateEnabled.load(std::memory_order_relaxed);
}

void InputNode::setNoiseGateThreshold(float thresholdDb) {
    mNoiseGate.setThreshold(thresholdDb);
}

float InputNode::getInputLevel(int channel) const {
    return mLevelMeter.getPeakDb(channel);
}

float InputNode::getInputLevelLinear(int channel) const {
    return (channel == 0) ? mLevelMeter.getPeakL() : mLevelMeter.getPeakR();
}

bool InputNode::isClipping() const {
    return mLevelMeter.isClipping();
}

bool InputNode::isNoiseGateOpen() const {
    return mNoiseGate.isOpen();
}

int64_t InputNode::getInputLatencyFrames() const {
    return mInputLatencyFrames.load();
}

float InputNode::getInputLatencyMs() const {
    if (mSampleRate <= 0) return 0.0f;
    return static_cast<float>(mInputLatencyFrames.load()) / mSampleRate * 1000.0f;
}

void InputNode::updateLatency() {
    mInputLatencyFrames.store(mCaptureStream ? mCaptureStream->captureStreamLatencyFrames() : 0);
}

// Monitoring functions
void InputNode::setMonitoringEnabled(bool enabled) {
    bool wasEnabled = mMonitoringEnabled.load();
    mMonitoringEnabled.store(enabled, std::memory_order_relaxed);

    if (enabled && !wasEnabled) {
        // Clear monitoring buffer when enabling to avoid stale data
        mMonitoringBuffer.clear();
        LOGI("Monitoring enabled");
    } else if (!enabled && wasEnabled) {
        LOGI("Monitoring disabled");
    }
}

bool InputNode::isMonitoringEnabled() const {
#if defined(WMA_TEST_HOOKS)
    // WD-1.3 — la compuerta. Ver la nota de los ganchos arriba.
    if (gInputNodeHoldInCallback.load(std::memory_order_acquire)) {
        gInputNodeIsInCallback.store(true, std::memory_order_release);
        while (gInputNodeHoldInCallback.load(std::memory_order_acquire)) {
            std::this_thread::yield();
        }
        gInputNodeIsInCallback.store(false, std::memory_order_release);
    }
#endif
    return mMonitoringEnabled.load(std::memory_order_relaxed);
}

void InputNode::setMonitoringVolume(float volume) {
    // Clamp to 0-1 range
    float clampedVolume = std::max(0.0f, std::min(1.0f, volume));
    mMonitoringVolume.store(clampedVolume, std::memory_order_relaxed);
}

float InputNode::getMonitoringVolume() const {
    return mMonitoringVolume.load(std::memory_order_relaxed);
}

int InputNode::getMonitoringSamples(float* outputBuffer, int numFrames) {
    if (!mMonitoringEnabled.load(std::memory_order_relaxed)) {
        // Monitoring disabled, fill with silence
        std::memset(outputBuffer, 0, numFrames * 2 * sizeof(float));
        return 0;
    }

    size_t samplesToRead = static_cast<size_t>(numFrames * 2);
    size_t available = mMonitoringBuffer.availableToRead();

    // DEBUG: Log read attempts periodically
    // WD-1.1 — log periodico borrado (macros no condicionales en este archivo).

    // If not enough data, read what's available instead of returning silence
    size_t actualSamplesToRead = samplesToRead;
    int actualFrames = numFrames;

    if (available < samplesToRead) {
        // Read what we have, fill rest with silence
        if (available >= 2) {  // At least 1 stereo frame
            actualSamplesToRead = (available / 2) * 2;  // Round down to stereo frames
            actualFrames = static_cast<int>(actualSamplesToRead / 2);

            // DEBUG: Log partial read
            mMonitorPartialReads.bump();  // WD-1.1 — era un LOGW incondicional
        } else {
            // Really nothing available
            std::memset(outputBuffer, 0, numFrames * 2 * sizeof(float));
            return 0;
        }
    }

    // Read from monitoring buffer
    bool success = mMonitoringBuffer.read(outputBuffer, actualSamplesToRead);
    if (!success) {
        std::memset(outputBuffer, 0, numFrames * 2 * sizeof(float));
        mMonitorReadFailures.bump();  // WD-1.1 — era un LOGE incondicional
        return 0;
    }

    // Fill remaining with silence if we did a partial read
    if (actualSamplesToRead < samplesToRead) {
        std::memset(outputBuffer + actualSamplesToRead, 0,
                   (samplesToRead - actualSamplesToRead) * sizeof(float));
    }

    // DEBUG: Log sample values occasionally
    // WD-1.1 — log periodico borrado.

    return actualFrames;
}

// FIX PHASE 7.2: Feed external audio input (from USB backend)
void InputNode::feedExternalInput(const float* inputData, int numFrames) {
    if (inputData == nullptr || numFrames <= 0) {
        return;
    }
    // REQ-065 D33 — exclusion con el hilo de captura del stream propio: sin la bandera, este
    // bloque no aporta mic.
    DspTurn turn(mInputDspBusy);
    if (!turn.owned()) {
        return;
    }

    // El recorte va ANTES de la copia y su resultado lo usa TODO lo de abajo.
    // Antes no: `numSamples` se calculaba antes de recortar y quedaba `const`,
    // asi que el `std::copy` escribia el largo original en un buffer mas chico.
    // Ver la nota de clampToWorkBuffers() en el header.
    numFrames = clampToWorkBuffers(numFrames);
    if (numFrames <= 0) {
        return;
    }
    const size_t numSamples = static_cast<size_t>(numFrames) * 2;

    std::copy(inputData, inputData + numSamples, mTempBuffer.data());
    processCapturedBlock(mTempBuffer.data(), numFrames, mUsbFeedDrops);
}

int InputNode::processDirectInputBlock(const float* inputData, int numFrames, float* out) {
    if (inputData == nullptr || out == nullptr || numFrames <= 0) {
        return 0;
    }
    // REQ-065 D33 — misma exclusion que `feedExternalInput`: sin la bandera el bloque sale sin mic.
    DspTurn turn(mInputDspBusy);
    if (!turn.owned()) {
        return 0;
    }
    numFrames = clampToWorkBuffers(numFrames);
    if (numFrames <= 0) {
        return 0;
    }
    std::copy(inputData, inputData + static_cast<size_t>(numFrames) * 2, out);
    applyInputDsp(out, numFrames);
    publishToAnalysisRing(out, numFrames);
    return numFrames;
}

// ========== REQ-012 S2 — RE-PREPARAR AL RATE REAL ==========

bool InputNode::reconfigureForRate(int sampleRate, std::chrono::milliseconds timeout) {
    if (sampleRate <= 0) {
        LOGW("reconfigureForRate: rate invalido (%d), no se toca nada", sampleRate);
        return false;
    }

    // El drenaje primero. Si no se confirma, NO se re-prepara: `prepare()` hace
    // `resize()` de los rings y de los buffers de trabajo, y correrlo con el thread
    // de captura adentro es el use-after-free que este REQ existe para no cometer.
    CaptureQuiesce quiesce(*this, timeout);
    if (!quiesce.drained()) {
        LOGW("reconfigureForRate: sin drenaje confirmado, el nodo queda como estaba");
        return false;
    }

    // El maxBlockSize se PRESERVA. Este metodo es sobre el rate; cambiar las dos
    // cosas a la vez haria que un test que se mueve no dijera cual de las dos fue.
    prepare(sampleRate, mMaxBlockSize);
    setCaptureSampleRate(sampleRate);

    // REQ-012 S3 — RECONFIGURAR ES UNA COSTURA, y hay que decirlo.
    //
    // Dos cosas rompieron la continuidad de lo que el afinador venia integrando:
    // los bloques descartados mientras duro el quiesce (los cuenta
    // `capturedBlocksGated()`), y el cambio de escala temporal. Integrar a traves
    // de eso y publicar CONVERGIDO es el modo de falla inseguro que REQ-009
    // persiguio cuatro veces.
    //
    // 🔴 LO ESTAMPA EL THREAD DE CONTROL, y eso contradice de entrada la invariante
    // que documenta `AnalysisRing::reportCaptureDiscontinuity()` —"en cada topologia
    // hay UN SOLO thread que avisa, y es el que escribe el ring"—. **La restituye el
    // drenaje**: aca adentro el thread de captura esta afuera y confirmado, y el otro
    // escritor (`feedExternalInput`, desde el de salida) es precondicion declarada de
    // este metodo. Con los dos quietos, el control es momentaneamente el unico
    // escritor, que es exactamente lo que la invariante pide.
    //
    // Por eso NO hace falta la bandera pendiente de iOS/USB: alla el que detecta no
    // puede parar al que escribe. Aca si lo paro.
    //
    // Va ADENTRO del scope del quiesce a proposito. Un renglon mas abajo —despues de
    // que el destructor reabra la compuerta— ya habria otro escritor posible, y el
    // load-then-store de la costura dejaria de ser seguro.
    //
    // Y sin `framesAhead`: no hay cola por delante como la de `CoreAudioBackend`. El
    // hueco es aca, entre lo que ya entro y lo que viene.
    //
    // El RATE no se estampa desde aca. `processCapturedBlock` ya hace
    // `ring->setCaptureRate(...)` en cada bloque, o sea que el escritor lo publica
    // junto con las muestras que describe. Hacerlo tambien desde el control seria un
    // segundo escritor de ese campo — romper la invariante en el mismo gesto de
    // respetarla, y ademas decir el rate nuevo sobre muestras que todavia son viejas.
    if (auto* ring = mAnalysisRing.load(std::memory_order_acquire)) {
        ring->reportCaptureDiscontinuity();
    }
    return true;
}

// ========== REQ-012 S1 — EL QUIESCE DEL THREAD DE CAPTURA ==========

InputNode::CaptureQuiesce::CaptureQuiesce(InputNode& node, std::chrono::milliseconds timeout)
    : mNode(node), mDrained(false) {
    // 1. Cerrar. Desde aca ningun bloque NUEVO entra al DSP de entrada.
    mNode.mCaptureGateClosed.store(true, std::memory_order_release);

    // 2. Drenar el que pueda estar adentro AHORA.
    //
    // Hacen falta LOS DOS pasos, por la misma razon que en
    // `AudioEngine::ReconfigureQuiesce`: la compuerta sola deja adentro al que
    // ya la habia leido abierta, y el drenaje solo no impide que entre uno nuevo.
    //
    // Polling con deadline. 200 us es la misma cadencia que
    // `spinForCallbackDrain()`: ~1/13 de un bloque, corto para no alargar el
    // silencio y largo para no quemar el core.
    const auto deadline = std::chrono::steady_clock::now() + timeout;
    while (mNode.mCaptureInFlight.load(std::memory_order_acquire) != 0) {
        if (std::chrono::steady_clock::now() >= deadline) {
            // NO se afirma el drenaje. El llamador no debe re-preparar: el
            // `resize()` de `prepare()` correria bajo un thread de captura que
            // sigue usando esos buffers. Misma eleccion que `setInputNode()`,
            // que prefiere filtrar un nodo antes que arriesgar un UAF.
            LOGW("CaptureQuiesce: no se pudo confirmar el drenaje de la captura en %lldms",
                 static_cast<long long>(timeout.count()));
            return;
        }
        std::this_thread::sleep_for(std::chrono::microseconds(200));
    }
    mDrained = true;
}

InputNode::CaptureQuiesce::~CaptureQuiesce() {
    // Reabrir SIEMPRE, drenado o no. Dejarla cerrada tras un drenaje fallido
    // silenciaria la captura para siempre — el modo de falla seria peor que
    // aquel del que la compuerta protege, y ademas invisible.
    mNode.mCaptureGateClosed.store(false, std::memory_order_release);
}
