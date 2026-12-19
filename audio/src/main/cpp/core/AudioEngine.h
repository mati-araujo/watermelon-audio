#pragma once

// Forward declaration — Oboe is only needed in AudioEngine.cpp (legacy path)
namespace oboe { class AudioStream; }

#include <algorithm>
#include <cmath>
#include <vector>
#include <memory>
#include <atomic>
#include <mutex>
#include <condition_variable>
#include <thread>
#include "../backends/IAudioBackend.h"
#include "../effects/EffectChain.h"
#include "../platform/RtCounter.h"
#include "WaveformCapture.h"
#include "OutputStage.h"
#include "DualTouchManager.h"
#include "OscillatorBank.h"
#include "../nodes/MixerNode.h"
#include "../nodes/OscillatorNode.h"
#include "../nodes/EffectChainNode.h"
#include "graph/AudioBuffer.h"
#include "../voice/VoiceManager.h"
// TouchTriggerSource.h only needed in AudioEngine.cpp
#include "SynthEngineDispatcher.h"
#include "../sequencer/ArpSequencer.h"
#include "../looper/AudioLooper.h"
#include "../looper/Transport.h"
#include "../looper/PreRollRing.h"
#include "../dsp/MasterStage.h"
#include "FadeController.h"
#include "ChordHarmony.h"

// Forward declarations (full includes in AudioEngine.cpp)
class InputNode;
namespace watermelon_audio { class BackendManager; }

// Include for shared_ptr atomic operations
#include <memory>

/**
 * @brief Estados del ciclo de vida del motor de audio
 *
 * Estados válidos y transiciones:
 * Stopped -> Starting -> Running -> Stopping -> Stopped
 */
enum class EngineState {
    Stopped,   ///< Motor detenido, sin stream activo
    Starting,  ///< Iniciando stream, en transición
    Running,   ///< Stream activo, procesando audio
    Stopping   ///< Deteniendo stream, en transición
};

// DualTouchMixMode enum moved to DualTouchManager.h

/**
 * @brief Audio processing mode determined per-callback.
 *
 * Each mode maps to a dedicated render method in AudioEngine.
 */
enum class AudioProcessingMode {
    INPUT_FX,       ///< Input signal through effect chain (oscillator disabled)
    SOUNDFONT,      ///< SoundFont engine (tsf polyphony)
    VOICE_SYSTEM,   ///< Polyphonic voice manager
    SINGLE_TOUCH,   ///< Single oscillator/engine + arp + effects
    DUAL_TOUCH      ///< Two independent oscillators/engines
};

/**
 * @class AudioEngine
 * @brief Motor de audio principal con gestión robusta de ciclo de vida
 *
 * Implementa:
 * - Gestión de estado thread-safe con máquina de estados
 * - Sincronización correcta entre UI y audio threads
 * - Protección contra múltiples start/stop simultáneos
 * - Cleanup garantizado de recursos (RAII)
 * - Lock-free audio processing path
 * - Manejo de desconexión de hardware (Fase 2.1.4)
 * - Backend abstraction for USB audio support (Phase 1)
 *
 * Audio processing is now always routed through the IAudioCallback interface.
 * The legacy direct-Oboe path uses an internal OboeCallbackAdapter.
 */
class AudioEngine : public watermelon_audio::IAudioCallback {
public:
    AudioEngine();
    ~AudioEngine();

    // Prevenir copia y movimiento (singleton-like behavior)
    AudioEngine(const AudioEngine&) = delete;
    AudioEngine& operator=(const AudioEngine&) = delete;
    AudioEngine(AudioEngine&&) = delete;
    AudioEngine& operator=(AudioEngine&&) = delete;

    /**
     * @brief Inicia el motor de audio
     * @return true si se inició correctamente, false si ya estaba iniciado
     *
     * Thread-safe: Puede llamarse desde cualquier thread
     * Idempotente: Llamadas múltiples son seguras (solo la primera tiene efecto)
     */
    bool start(int fadeTimeMs = 10);

    /**
     * @brief Detiene el motor de audio
     *
     * Thread-safe: Puede llamarse desde cualquier thread
     * Blocking: Espera a que los callbacks de audio terminen antes de retornar
     * Idempotente: Llamadas múltiples son seguras
     */
    void stop();

    /**
     * @brief Establece el volumen maestro (0.0 - 1.0)
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void setMasterVolume(float volume);

    /**
     * @brief Nivel del instrumento (0.0 – 1.0). RT-safe, lock-free.
     *
     * Escala synth + FX y NO los loops, porque se aplica antes de que
     * AudioLooper mezcle la reproducción. Ese punto es también el del fade, y la
     * posición es deliberada: el tap de grabación del looper lee la señal
     * DESPUÉS de este gain, así que se graba lo que se escucha. Mover esto
     * mientras hay una toma en curso queda horneado en el loop.
     *
     * Es independiente del monitoring de entrada: junto con
     * wma_input_set_monitoring_volume forma el balance instrumento/entrada como
     * dos controles ortogonales. El motor no los linkea.
     */
    void setSynthVolume(float volume);

    /**
     * @brief Inicia el motor con fade in
     * @param fadeTimeMs Duración del fade in en milisegundos
     */
    bool startWithFade(int fadeTimeMs);

    /**
     * @brief Arranca el motor SIN abrir ningun dispositivo de audio (WD-2.1).
     *
     * El llamador pasa a ser dueno del reloj: nada suena hasta que alguien
     * llame a renderBlock(), y cada llamada avanza el motor exactamente ese
     * numero de frames. No hay thread de audio, no hay backend, no hay device.
     *
     * TRES CONSUMIDORES, UN MECANISMO — y por eso este metodo existe:
     *
     *  - La suite golden (WD-2.2) necesita renderizar determinicticamente sin
     *    hardware. Hoy los tests lo esquivan llamando a onAudioReady() por
     *    fuera del contrato; esto lo vuelve el contrato.
     *  - El desktop (WD-9.1) necesita testear el motor en un runner de CI que
     *    no tiene tarjeta de sonido.
     *  - Un plugin de DAW, si algun dia se compromete, NO ABRE UN DISPOSITIVO:
     *    el host le pasa un buffer y le pide un bloque. Esto es exactamente eso.
     *
     * @param sampleRate      Hz. Se publica en `mOfflineSampleRate`, el rung del medio
     *                        de la cadena del rate: es de donde lo leen los DOS lectores
     *                        (`currentSampleRate()` y `controlSampleRate()`) cuando no hay
     *                        stream que conteste, y en un render offline no hay.
     * @param maxBlockFrames  El bloque mas grande que el llamador va a pedir.
     *                        Tope duro 4096: los scratch de EffectChain se
     *                        alocan a 8192 samples (4096 frames estereo) en su
     *                        constructor, y pasarse activa su guarda de
     *                        overflow, que devuelve SILENCIO. Preferible
     *                        rechazarlo aca, donde se puede decir por que.
     * @return false si el motor no estaba detenido, o si los parametros no son
     *         validos.
     */
    bool startOffline(int sampleRate, int maxBlockFrames);

    /**
     * @brief Renderiza un bloque. El llamador es dueno de los buffers (WD-2.1).
     *
     * Es el mismo camino de DSP que recorre un callback real — no una ruta
     * paralela que pueda divergir. Esa identidad es el punto: un golden
     * capturado aca vale para el audio que sale por el parlante.
     *
     * @param output  interleaved estereo, frames*2 floats. Se sobreescribe.
     * @param input   interleaved estereo o nullptr. nullptr significa "sin
     *                entrada", que el motor lee como "no estoy en INPUT_FX".
     * @param frames  <= maxBlockFrames declarado en startOffline().
     */
    bool renderBlock(float* output, const float* input, int frames);

    /**
     * @brief Como renderBlock(), mas los taps de la mezcla de la cancion (REQ-055 S12).
     *
     * @param output      premezcla (con el perfil RAW) o la salida del perfil vigente.
     * @param fx          frames*2 floats: el retorno del bus «Espacio», con el master del looper.
     * @param tracks      trackCount*frames*2 floats: el seco post-fader/post-paneo de cada pista.
     * @return false si no es un render offline en curso, o los argumentos no sirven.
     *         `fx` y `tracks` se ponen en cero antes de renderizar; un bloque sin cancion los deja asi.
     */
    bool renderBlockTaps(float* output, float* fx, float* tracks, int trackCount, int frames);

    // ===== Mezcla y master de la cancion (REQ-055 S12, ADR-0013) =====

    /// Perfil de salida de applyMasterAndProtectOutput.
    enum class OutputProfile : int {
        Protected = 0,   ///< la cadena de siempre (default; Android e iOS)
        Master = 1,      ///< MasterStage (ganancia + limitador true-peak) y despues el volumen de monitoreo
        Raw = 2,         ///< nada. Solo una instancia offline
    };

    /// Crea (la primera vez) y publica el bus «Espacio». Control; el RT puede estar corriendo.
    bool ensureSongBus();
    /// Fija la mezcla de una pista de la cancion. Crea el bus la primera vez.
    bool setSongMixTrack(int track, float gain, float pan, float send);
    bool setSongMixSpace(const wm::SongSpaceParams& params);
    /// Tiempo maximo del delay del bus «Espacio» (ms) al sample rate vigente: la linea del
    /// DelayEffect tiene un largo fijo en muestras, asi que a 192 kHz son ~1000 ms, no 2000.
    float songDelayMaxMs() const;
    /// Parametros del master (cualquier hilo; los lee el RT una vez por bloque).
    void setMasterStageParams(const wm::MasterParams& params) { mMasterStage.configureMaster(params); }
    /// false si RAW y el motor no esta en un render offline (nunca salida sin proteger a un DAC).
    bool setOutputProfile(OutputProfile profile);
    OutputProfile getOutputProfile() const {
        return static_cast<OutputProfile>(mOutputProfile.load(std::memory_order_acquire));
    }
    int masterStageLatencyFrames() const { return mMasterStage.latencyFrames(); }

    /// true si el motor arranco con startOffline() (WD-2.1).
    bool isOffline() const { return mOfflineMode.load(std::memory_order_acquire); }

    /// El `maxBlockFrames` del render offline en curso; 0 fuera de el (REQ-055 S2).
    int offlineMaxBlockFrames() const {
        return mOfflineMaxBlockFrames.load(std::memory_order_acquire);
    }

    /**
     * @brief El `BackendManager` de ESTA instancia (REQ-055 S2).
     *
     * Hasta S2 el motor iba siempre a `BackendManager::getInstance()`, el global. Con
     * un solo motor por proceso eran el mismo objeto; con una segunda instancia (el
     * render offline de Studio) el motor offline le preguntaba el rate y el estado al
     * stream del VIVO, y `setUseBackendManager(true)` le robaba el callback. Lo fija
     * `wma_engine_create()`; sin fijar (un `AudioEngine` construido a mano en un
     * test), cae al global como antes.
     *
     * No lo toma ownership. Se fija antes de usar el motor y no cambia despues.
     */
    void setBackendManager(watermelon_audio::BackendManager* manager) {
        mBackendManager = manager;
    }

    /**
     * @brief Detiene el motor con fade out
     * @param fadeTimeMs Duración del fade out en milisegundos
     */
    void stopWithFade(int fadeTimeMs);

    /**
     * @brief Pausa el audio con fade out (mantiene el stream activo)
     * @param fadeTimeMs Duración del fade out en milisegundos
     */
    void pauseWithFade(int fadeTimeMs);

    /**
     * @brief Reanuda el audio con fade in
     * @param fadeTimeMs Duración del fade in en milisegundos
     */
    void resumeWithFade(int fadeTimeMs);

    /**
     * @brief Actualiza parámetros XY de los osciladores
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void updateXY(float x, float y);

    /**
     * @brief Establece la frecuencia y amplitud directamente
     * @param frequency Frecuencia en Hz (20Hz - 20000Hz)
     * @param amplitude Amplitud (0.0 - 1.0)
     *
     * Este método permite establecer frecuencias exactas sin conversión XY,
     * lo cual es esencial para cuantización de escalas musicales.
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void setFrequencyAndAmplitude(float frequency, float amplitude);

    /**
     * @brief Sets the dynamic frequency range for XY mapping (Phase 10A).
     * Lock-free: Safe to call from any thread.
     */
    void setFrequencyRange(float minHz, float maxHz);

    /**
     * @brief Cambia el tipo de oscilador activo
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void setOscillatorType(int typeId);

    // ========== VOICE FILTER (Phase 6) ==========

    void setVoiceFilterEnabled(bool enabled);
    void setVoiceFilterCutoff(float hz);
    void setVoiceFilterResonance(float q);
    void setVoiceFilterMode(int mode);  // 0=LP, 1=HP, 2=BP

    // ========== SYNTH ENGINE SYSTEM (Phase 6) ==========

    /**
     * @brief Set the active synthesis engine type
     * @param engineType Engine ID (0=CLASSIC, 1=KS, 2=FM, 3=WT, 4=GRAIN, 5=SUPER, 6=SF)
     *
     * CLASSIC (0) uses the legacy AudioSource oscillators unchanged.
     * Other types delegate to the corresponding SynthEngine instance.
     * Lock-free: Safe to call from any thread.
     */
    void setEngineType(int engineType);

    /**
     * @brief Get the current engine type
     * @return Engine type ID
     */
    int getEngineType() const {
        return mEngineDispatcher.getEngineType();
    }

    /**
     * @brief Set a parameter on the current synth engine
     * @param paramId Parameter index (0 to MAX_ENGINE_PARAMS-1)
     * @param value Parameter value (typically 0.0-1.0)
     *
     * No-op for CLASSIC engine (classic oscillators have no engine params).
     * Lock-free: Safe to call from any thread.
     */
    void setEngineParameter(int paramId, float value);

    /**
     * @brief Cuantos parametros expone el engine de este tipo
     * @param engineType Engine type ID
     * @return El conteo que el engine IMPLEMENTA; 0 si `engineType` no es un
     *         SynthEngine (CLASSIC) o no existe.
     *
     * NO depende de cual sea el engine ACTIVO: una UI construye los controles de
     * todos los engines antes de que el usuario elija uno.
     *
     * Thread de control. No es parte del camino RT.
     */
    int getEngineParameterCount(int engineType) const;

    /**
     * @brief Metadata de UN parametro del engine de este tipo
     * @param engineType Engine type ID
     * @param paramIndex Indice en [0, getEngineParameterCount(engineType))
     * @param[out] outDef Se escribe SOLO si la funcion devuelve true
     * @return false si `engineType` o `paramIndex` estan fuera de rango
     *
     * Los `const char*` de `outDef` apuntan a LITERALES DE COMPILACION de cada
     * engine: no caducan nunca. Es la diferencia con `getSoundFontPresetName`,
     * cuyo puntero muere al descargar el SoundFont.
     *
     * Thread de control. No es parte del camino RT.
     */
    bool getEngineParameterDef(int engineType, int paramIndex,
                               EngineParameterDef& outDef) const;

    // ========== SOUNDFONT ENGINE (Phase 8) ==========

    /**
     * @brief Load a SoundFont from a memory buffer
     * @param data Raw .sf2 file data
     * @param size Size in bytes
     * @return true if loading succeeded
     *
     * NOT RT-safe — call from JNI/background thread.
     */
    bool loadSoundFont(const void* data, int size);

    /**
     * @brief Load a SoundFont from a file path using mmap (zero-copy)
     * @param path Absolute path to .sf2 file
     * @return true if loading succeeded
     */
    bool loadSoundFontFromPath(const char* path);

    /**
     * @brief Load a SoundFont from a sub-region of a file descriptor (mmap).
     * @param fd     Open, readable fd. Owned by the caller (not dup'd/closed here).
     * @param offset Byte offset of the SoundFont within the fd's file.
     * @param length Length of the SoundFont region, in bytes.
     * @return true if loading succeeded
     *
     * For bundled assets exposed as an AssetFileDescriptor (Play Asset
     * Delivery). Synchronous; the fd only needs to stay open for the call.
     */
    bool loadSoundFontFromFd(int fd, int64_t offset, int64_t length);

    /**
     * @brief Unload the current SoundFont
     */
    void unloadSoundFont();

    /**
     * @brief Set the active preset for SoundFont engine
     * @param presetIndex Preset index (0 to presetCount-1)
     */
    void setSoundFontPreset(int presetIndex);

    /**
     * @brief Get number of presets in loaded SoundFont
     * @return Preset count, or 0 if none loaded
     */
    int getSoundFontPresetCount() const;

    /**
     * @brief Get preset name by index
     * @return Name string, or nullptr
     */
    const char* getSoundFontPresetName(int presetIndex) const;

    /**
     * @brief Get the MIDI key range for a SoundFont preset (Phase 10B)
     * @param presetIndex Preset index
     * @param outMinKey Lowest MIDI key with samples
     * @param outMaxKey Highest MIDI key with samples
     * @return true if preset exists
     */
    bool getSoundFontPresetKeyRange(int presetIndex, int& outMinKey, int& outMaxKey) const;

    /**
     * @brief Get the SF2 bank + GM program for a SoundFont preset.
     * @param presetIndex Preset index
     * @param outBank SF2 bank (128 = GM percussion kit)
     * @param outProgram GM program number (0-127)
     * @return true if preset exists
     */
    bool getSoundFontPresetBankProgram(int presetIndex, int& outBank, int& outProgram) const;

    /**
     * @brief Check if a SoundFont is loaded
     */
    bool isSoundFontLoaded() const;

    /**
     * @brief Start/update a SoundFont note for a touch point (audio thread)
     * @param touchId Touch index (0 to 9)
     * @param midiNote MIDI note (0-127)
     * @param velocity Velocity (0.0-1.0)
     */
    void sfNoteOn(int touchId, int midiNote, float velocity);

    /**
     * @brief Release a SoundFont note for a touch point (audio thread)
     * @param touchId Touch index (0 to 9)
     */
    void sfNoteOff(int touchId);

    /**
     * @brief Release all SoundFont notes
     */
    void sfNoteOffAll();

    /**
     * @brief Release every active SoundFont touch except @p keepTouchId.
     *
     * Designed for single-touch XY drag flows where the UI must release
     * leftover dual-touch slots without paying one JNI call per slot.
     * Lock-free: enqueues a single event onto the SoundFontEngine queue;
     * the touch-state scan runs on the audio thread.
     */
    void sfNoteOffAllExcept(int keepTouchId);

    /**
     * @brief REQ-008 — cambia el nivel de un toque que YA esta sonando.
     *
     * Multiplicador con neutro en `1.0`, por toque, sin volver a atacar la nota.
     * Multiplica contra la expresion global (`PARAM_EXPRESSION`), que no cambia de
     * semantica. Un toque inactivo se ignora sin efecto (AC-008.5).
     *
     * 🔴 NO LA INTERCEPTA EL ARPEGIADOR, y eso es deliberado. `sfNoteOn` desvia el
     * toque 0 al `ArpSequencer` cuando esta habilitado, asi que en ese estado el slot
     * 0 del SoundFontEngine no tiene voces y este llamado no hace nada. El arpegiador
     * no tiene hoy un concepto de expresion por toque al que reenviar: darle uno es
     * otro REQ, y fingir aca que lo tiene seria peor que el no-op.
     *
     * @param touchId Indice de toque (0 a MAX_TOUCHES-1); fuera de rango se ignora
     * @param expression Multiplicador de nivel, neutro en 1.0
     */
    void sfSetTouchExpression(int touchId, float expression);

    /**
     * @brief REQ-042 — la perilla de la ambiencia del SoundFont, por instancia y sin CC.
     *
     * Escala el send de reverb y el de chorus de TODAS las voces del font —generador +
     * moduladores, incluido el default #8/#9 con CC91/CC93 en reset— ANTES de las unidades
     * (freeverb + chorus a la FluidSynth). La salida seca no cambia. 0..1 por bus, lineal sobre
     * la amplitud del send (0,5 = −6 dB, 0,1 = −20 dB); default 1/1 (= FluidSynth); con 0/0 el
     * motor rinde el seco muestra a muestra.
     *
     * Es un ajuste del INSTRUMENTO, no del font: sobrevive a `reset()`, al cambio y la descarga
     * de font y a `prepare()` con otro rate. Fuera de rango satura; NaN deja ese bus como estaba
     * y deja rastro en el registro. Cruza al thread de audio por atomicos, sin cola ni lock;
     * en caliente el render alcanza el objetivo con un slew de 5 ms por muestra (AC-042.7:
     * sin el, conmutar 0/0 → 1/1 con nota sostenida era hasta 10× mas brusco que el note-on).
     * NO RT-safe por el aviso del NaN: thread de control.
     */
    void sfSetAmbience(float reverb, float chorus);

    /// El OBJETIVO del bus de reverb (lo que dejo el set), no el valor en transito. Cualquier thread.
    float sfGetAmbienceReverb() const;

    /// Idem para el bus de chorus.
    float sfGetAmbienceChorus() const;

    /**
     * @brief Cambia el tipo de modulador activo
     * @param typeId Tipo de modulador (0=NONE, 1=BURST, 2=AM, 3=FM, 4=PWM, 5=ENV, 6=RING, 7=GATE)
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void setModulatorType(int typeId);

    /**
     * @brief Establece un parámetro del modulador activo
     * @param paramId Identificador del parámetro (específico del modulador)
     * @param value Valor del parámetro (típicamente 0.0 - 1.0)
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void setModulatorParameter(int paramId, float value);

    /**
     * @brief Obtiene muestras de forma de onda para visualización
     * @param buffer Buffer de salida (debe ser no-null)
     * @param size Tamaño del buffer (máximo 1024)
     * @return Número de samples escritos (0 si buffer es null o size inválido)
     *
     * Thread-safe: Usa spinlock ligero para acceso al buffer circular
     */
    int getWaveformSamples(float* buffer, int size);

    // Effect chain access methods (thread-safe, delegan a EffectChain)
    // CRITICAL FIX: Each mutation must call incrementStateVersion() for StateSynchronizer to detect changes
    bool addEffect(EffectType type) {
        bool result = mEffectChain.addEffect(type);
        if (result) incrementStateVersion();
        return result;
    }
    void removeEffect(size_t index) {
        mEffectChain.removeEffect(index);
        incrementStateVersion();
    }
    void clearAllEffects() {
        mEffectChain.clearAllEffects();
        incrementStateVersion();
    }
    void reorderEffects(size_t from, size_t to) {
        mEffectChain.reorderEffects(from, to);
        incrementStateVersion();
    }
    void setBypass(size_t index, bool bypass) {
        mEffectChain.setBypass(index, bypass);
        incrementStateVersion();
    }
    bool getBypass(size_t index) const { return mEffectChain.getBypass(index); }
    void setEffectsBypass(bool bypass) {
        mEffectChain.setGlobalBypass(bypass);
        incrementStateVersion();
    }
    bool isEffectsBypassed() const { return mEffectChain.getGlobalBypass(); }
    void setParameter(size_t index, int paramId, float value) {
        mEffectChain.setParameter(index, paramId, value);
        incrementStateVersion();
    }

    /**
     * Apply many parameter updates with a single state-version bump.
     *
     * Scene-load fast path. Each update writes directly through the existing
     * lock-free atomic snapshot on EffectChain — individual params are
     * std::atomic, so audio-thread reads remain consistent. We bump the state
     * version exactly once at the end so the Kotlin-side StateSynchronizer
     * emits a single coherent post-batch state.
     *
     * Out-of-range effect indices are skipped silently.
     */
    void setParametersBatch(const int* effectIndices,
                            const int* paramIds,
                            const float* values,
                            size_t count) {
        if (count == 0 || effectIndices == nullptr || paramIds == nullptr || values == nullptr) {
            return;
        }
        const size_t chainSize = mEffectChain.getNumEffects();
        bool anyApplied = false;
        for (size_t i = 0; i < count; ++i) {
            const int idx = effectIndices[i];
            if (idx >= 0 && static_cast<size_t>(idx) < chainSize && std::isfinite(values[i])) {
                mEffectChain.setParameter(static_cast<size_t>(idx), paramIds[i], values[i]);
                anyApplied = true;
            }
        }
        if (anyApplied) incrementStateVersion();
    }

    float getParameter(size_t index, int paramId) const { return mEffectChain.getParameter(index, paramId); }
    void savePreset(size_t presetId, const std::string& name) { mEffectChain.savePreset(presetId, name); }
    void loadPreset(size_t presetId) {
        mEffectChain.loadPreset(presetId);
        incrementStateVersion();
    }
    void setAutomationParameter(size_t effectIndex, int paramId, float xyValue) {
        mEffectChain.setAutomationParameter(effectIndex, paramId, xyValue);
        incrementStateVersion();
    }

    // ========== XY MAPPING CONFIG (Phase 4) ==========

    void setMappingConfig(int axis, int effectIndex, int paramId,
                          int curve, int polarity,
                          float mapMin, float mapMax, bool inverted) {
        mEffectChain.setMappingConfig(axis, effectIndex, paramId, curve, polarity, mapMin, mapMax, inverted);
    }
    void clearMappingConfig(int axis) {
        mEffectChain.clearMappingConfig(axis);
    }
    void applyAutomation(int axis, float normalizedValue) {
        mEffectChain.applyAutomation(axis, normalizedValue);
    }

    size_t getNumEffects() const { return mEffectChain.getNumEffects(); }
    EffectType getEffectType(size_t index) const { return mEffectChain.getEffectType(index); }
    bool isBypassed(size_t index) const { return mEffectChain.getBypass(index); }

    /**
     * @brief Ask the audio thread to clear all effect chain DSP state
     *        on its next onAudioReady callback.
     *
     * Lock-free request: sets an atomic flag read by the audio thread.
     * The actual EffectChain::reset() call happens on the audio thread
     * (race-free with process()). Call this from the UI / JNI thread
     * when the audio context changes in a way that would let stale
     * effect state bleed through — notably the chaos_pad → input_fx
     * mode transition, where a reverb tail cooked by loud synth audio
     * leaks into the first blocks of mic processing as a loud burst.
     *
     * Idempotent: multiple requests before the audio thread services
     * the flag collapse into a single reset.
     */
    void requestResetEffectChain() {
        mResetEffectChainPending.store(true, std::memory_order_release);
    }

    // ========== EFFECT ROUTING MODE ==========

    void setRoutingMode(RoutingMode mode) {
        mEffectChain.setRoutingMode(mode);
    }

    void setParallelMix(float mix) {
        mEffectChain.setParallelMix(mix);
    }

    void setFeedbackAmount(float amount) {
        mEffectChain.setFeedbackAmount(amount);
    }

    int getRoutingMode() const {
        return static_cast<int>(mEffectChain.getRoutingMode());
    }

    // ========== GLOBAL BPM (KORG FX) ==========

    /**
     * @brief Set global BPM for tempo-synced effects
     * @param bpm Beats per minute (20-300)
     * Lock-free: Safe to call from any thread
     */
    void setBpm(float bpm) {
        bpm = std::clamp(bpm, 20.0f, 300.0f);
        mBpm.store(bpm, std::memory_order_relaxed);
        mEffectChain.setBpm(bpm);
        mTransport.setBpm(bpm);
        incrementStateVersion();
    }

    /**
     * @brief Get current global BPM
     */
    float getBpm() const {
        return mBpm.load(std::memory_order_relaxed);
    }

    // ========== ARPEGGIATOR (Phase 7) ==========

    /** Get the ArpSequencer for direct configuration from JNI */
    ArpSequencer& getArpSequencer() { return mArpSequencer; }
    const ArpSequencer& getArpSequencer() const { return mArpSequencer; }

    AudioLooper& getAudioLooper() { return mAudioLooper; }
    const AudioLooper& getAudioLooper() const { return mAudioLooper; }

    /**
     * @brief Dispatcher for looper state-change events (push-based).
     *        The audio thread pushes onto its lock-free queue; a worker
     *        thread drains and invokes the registered sink (set by JNI).
     */
    wm::LooperEventDispatcher& getLooperEventDispatcher() {
        return mLooperEventDispatcher;
    }

    /** Musical transport (BPM, beats, metronome scheduler). */
    Transport& getTransport() { return mTransport; }
    const Transport& getTransport() const { return mTransport; }

    /** Recent-output ring used to seed pre-roll on startRecording. */
    PreRollRing& getPreRollRing() { return mPreRollRing; }
    const PreRollRing& getPreRollRing() const { return mPreRollRing; }

    // ========== VOCODER INTEGRATION ==========

    /**
     * @brief Set vocoder carrier frequency (syncs with XY pad)
     * @param frequency Frequency in Hz (20-2000Hz)
     *
     * Call this whenever the oscillator frequency changes to keep
     * the vocoder's internal carrier in sync with the XY pad control.
     * Lock-free: Safe to call from any thread
     */
    void setVocoderCarrierFrequency(float frequency) {
        mEffectChain.setVocoderCarrierFrequency(frequency);
    }

    /**
     * @brief Configure vocoder carrier source based on app mode
     * @param useInternalCarrier true = internal synth, false = input signal
     *
     * Mode configuration:
     * - OSCILLATOR mode (Chaos Pad): false - oscillator output is carrier, self-vocoding
     * - INPUT_FX mode: true - internal synth is carrier, mic is modulator
     * - MIX mode: true - internal synth controlled by XY, mic is modulator
     *
     * Lock-free: Safe to call from any thread
     */
    void setVocoderCarrierSource(bool useInternalCarrier) {
        mEffectChain.setVocoderCarrierSource(useInternalCarrier);
        incrementStateVersion();
    }

    /**
     * @brief Check if a vocoder effect is present in the chain
     * @return true if vocoder exists, false otherwise
     */
    bool hasVocoderEffect() const {
        return mEffectChain.findVocoderIndex() >= 0;
    }

    /**
     * @brief Configure vocoder modulator source
     * @param useExternalMod true = external mic, false = self-vocoding
     *
     * When in CHAOS_PAD mode with mic available, set to true to use
     * the microphone as the modulator signal.
     */
    void setVocoderModulatorSource(bool useExternalMod) {
        mEffectChain.setVocoderModulatorSource(useExternalMod);
    }

    // ========== DUAL TOUCH METHODS (Fase 1, delegated to DualTouchManager) ==========

    void setDualTouchMode(bool enabled);

    void updateDualTouch(
        float x1, float y1, float freq1, float amp1, float pressure1,
        float x2, float y2, float freq2, float amp2, float pressure2,
        float distance, float angle
    ) {
        mDualTouch.update(x1, y1, freq1, amp1, pressure1,
                          x2, y2, freq2, amp2, pressure2,
                          distance, angle);
    }

    void setDualTouchMixMode(DualTouchMixMode mode) {
        mDualTouch.setMixMode(mode);
        incrementStateVersion();
    }

    void setSecondaryOscillatorType(int typeId);

    bool getDualTouchMode() const {
        return mDualTouch.isEnabled();
    }

    /// Sonda de tests (REQ-052): bloques en que el engine del slot del dual touch
    /// se proceso (0 = principal, 1 = el otro). Ver DualTouchManager::slotBlocksRendered.
    uint64_t dualTouchSlotBlocksRendered(int slot) const {
        return mDualTouch.slotBlocksRendered(slot);
    }

    // ========== INPUT NODE INTEGRATION (Full-Duplex Monitoring) ==========

    /**
     * @brief Establece el InputNode para monitoring (pass-through de entrada a salida)
     * @param inputNode shared_ptr al InputNode (puede ser nullptr para desactivar)
     *
     * Thread-safe: Puede llamarse desde cualquier thread
     * Uses shared_ptr for safe lifetime management - audio callback holds
     * a local copy to prevent use-after-free if InputNode is released.
     */
    void setInputNode(std::shared_ptr<InputNode> inputNode);

    /**
     * @brief Re-prepara el InputNode para `sampleRate`, drenando LOS DOS escritores RT.
     *
     * `InputNode::reconfigureForRate()` sabe drenar el thread de CAPTURA y nada mas.
     * Pero el nodo tiene un segundo escritor: `feedExternalInput()` —USB, vocoder y
     * MIX— entra al mismo `processCapturedBlock()` desde `onAudioReady`, o sea desde
     * el thread de SALIDA. Llamar al del nodo a secas deja ese camino corriendo
     * contra el `resize()` de `prepare()`: el mismo use-after-free, por la puerta
     * menos transitada.
     *
     * Aca se cierran los dos, y el de salida NO necesita una compuerta nueva: alcanza
     * con el protocolo que `setInputNode()` ya usa para retirar un nodo — publicar
     * `nullptr` en `mInputNodeRt`, drenar los callbacks, y republicar. Un callback que
     * ya leyo el puntero se termina; uno nuevo ve `nullptr` y no toca el nodo.
     *
     * Devuelve si se re-preparo. `false` = no se toco nada, y el rate viejo sigue.
     */
    /**
     * @brief Por qué terminó `reconfigureInputNodeForRate()` (MINI-007).
     *
     * 🔴 EXISTE PARA QUE UN `false` NO SIRVA DE EXCUSA. Antes devolvía `bool`, y ese
     * bool decía "no se reconfiguró" por DOS razones que no se parecen en nada: no
     * había nodo publicado, o no se pudo confirmar el drenaje. Un llamador que
     * quisiera un fallback —re-preparar por el camino del nodo— no tenía forma de
     * distinguirlas, y hacerlo sobre el `false` indistinto habría re-preparado SIN
     * DRENAR el camino de salida: el use-after-free que REQ-012.2 existe para no
     * cometer, reintroducido por la puerta del arreglo.
     *
     * Con esto el fallback sólo se puede escribir para `SinNodoPublicado`, que es
     * justamente el caso en que es seguro — un nodo que el motor no publicó no es
     * alcanzable por el callback de salida.
     */
    enum class InputReconfigure {
        Reconfigurado,      ///< se drenó y se re-preparó
        SinNodoPublicado,   ///< el motor no tiene nodo: no hay nada que reconfigurar acá
        SinDrenaje,         ///< no se confirmó el drenaje — NO se tocó nada, y no hay atajo
        RateInvalido,       ///< el rate pedido no era utilizable
    };

    InputReconfigure reconfigureInputNodeForRate(int sampleRate);

    // ========== MODE SYSTEM (Stage 3) ==========

    /**
     * @brief Habilita o deshabilita el renderizado del oscilador
     * @param enabled true para habilitar, false para deshabilitar
     *
     * En modo INPUT_FX, el oscilador debe estar deshabilitado.
     * En modos CHAOS_PAD y MIX, el oscilador debe estar habilitado.
     * Lock-free: Seguro llamar desde cualquier thread
     */
    void setOscillatorEnabled(bool enabled);

    /**
     * @brief Verifica si el oscilador está habilitado
     */
    bool isOscillatorEnabled() const {
        return mOscillatorEnabled.load(std::memory_order_acquire);
    }

    // ========== MIXER NODE CONTROL (Phase 3.1) ==========
    //
    // There used to be six setters/getters here — setMixerCrossfade,
    // setMixerCrossfadeEnabled, setMixerOscillatorLevel, setMixerInputLevel and
    // the two getters — and not one of them had a caller, in any layer.
    //
    // They are gone rather than exposed, and the name is why:
    // "setMixerOscillatorLevel" wrote MixerNode input 0, which is not the
    // oscillator. handleMixMonitoring runs after applyEffectsAndLooper, so
    // input 0 carries the finished master bus — synth + FX + LOOPS, already
    // scaled by master volume. Exposing it would have shipped a control that
    // silently ducked the user's loops.
    //
    // The instrument-side level is setSynthVolume(), which is applied beside
    // the fade in applyEffectsAndLooper: upstream of the looper, downstream of
    // nothing that would make it configuration-dependent. It works in every
    // mode, with or without input monitoring, which is exactly what these six
    // could not do.

    // ========== EFFECT CHAIN NODE CONTROL (Phase 3.3) ==========

    /**
     * @brief Get the EffectChainNode for direct access (used by XYMapper)
     * @return Pointer to EffectChainNode, or nullptr if not available
     */
    EffectChainNode* getEffectChainNode() {
        return mEffectChainNode.get();
    }

    /**
     * @brief Set global wet/dry mix via EffectChainNode
     */
    void setEffectChainWetDry(float wet) {
        if (mEffectChainNode) {
            mEffectChainNode->setWetDryMix(wet);
            incrementStateVersion();
        }
    }

    /**
     * @brief Get global wet/dry mix from EffectChainNode
     */
    float getEffectChainWetDry() const {
        return mEffectChainNode ? mEffectChainNode->getWetDryMix() : 1.0f;
    }

    /**
     * @brief Get effect count from EffectChainNode
     */
    int getEffectChainNodeCount() const {
        return mEffectChainNode ? mEffectChainNode->getEffectCount() : 0;
    }

    // ========== OUTPUT NODE CONTROL (Phase 4.1) ==========

    /**
     * @brief Get output peak level (for UI meters)
     * @param channel 0 = left, 1 = right
     *
     * Reads OutputStage, which is where the signal actually ends up. These used
     * to read an OutputNode whose process() nobody called — so both returned 0
     * forever while audio played, and NoisyPad's guitar-mode level meter never
     * moved. See the note on OutputStage for why the meters live there now.
     * That node, and the dead AudioGraph path that was its only other user, are
     * gone.
     */
    float getOutputPeakLevel(int channel) const {
        return mOutputStage.getPeakLevel(channel);
    }

    /**
     * @brief Get output RMS level (for UI meters)
     * @param channel 0 = left, 1 = right
     */
    float getOutputRMSLevel(int channel) const {
        return mOutputStage.getRMSLevel(channel);
    }

    // ========== BACKEND MANAGER CONTROL (USB Audio Phase 1) ==========

    /**
     * @brief Enable/disable BackendManager for audio lifecycle
     *
     * When enabled, start()/stop() delegate to BackendManager
     * which can handle Oboe or USB audio backends.
     *
     * Must be called when engine is stopped.
     *
     * @param enabled true to use BackendManager, false for direct Oboe
     */
    void setUseBackendManager(bool enabled);

    /**
     * @brief Check if BackendManager is being used
     */
    bool isUsingBackendManager() const {
        return mUseBackendManager.load(std::memory_order_acquire);
    }

    // ========== IAUDIOCALLBACK IMPLEMENTATION ==========

    /**
     * @brief Main audio processing callback (backend-agnostic).
     *
     * Called from the audio thread by whichever backend is active (Oboe, USB, etc.)
     * via the IAudioCallback interface.
     *
     * RT-safe: No locks, no allocations, no syscalls.
     */
    watermelon_audio::IAudioCallback::Result onAudioReady(
        float* outputData,
        const float* inputData,
        int32_t numFrames) override;

    /**
     * @brief Called when backend encounters an error
     */
    /**
     * @brief REQ-009 S3 (3.3b) — el backend avisa que la captura perdio continuidad.
     *
     * Corre en el thread de SALIDA, que es el que escribe el `AnalysisRing` unas
     * lineas mas abajo via `feedExternalInput`. Traduce el aviso a una costura
     * posicionada sobre el ring del afinador y no hace nada mas. Si no hay
     * afinador escuchando, el nodo lo descarta solo.
     *
     * RT-safe: dos loads atomicos y un store.
     */
    void onCaptureDiscontinuity(uint64_t framesQueuedAhead) noexcept override;

    void onBackendError(watermelon_audio::BackendError error) override;

    /**
     * @brief Called when stream configuration changes
     */
    void onStreamConfigChanged(const watermelon_audio::StreamInfo& newInfo) override;

    /**
     * @brief El stream de ENTRADA renegocio (REQ-001 S1, 1.16).
     *
     * Solo lo llama un backend partido. Cuando llega, **manda sobre el rate de
     * captura**: en ese modo `onStreamConfigChanged` transporta el de salida, y
     * usarlo para la entrada seria publicar un numero de otro stream.
     */
    void onInputStreamConfigChanged(const watermelon_audio::StreamInfo& newInfo) override;

private:
    /**
     * @brief Core audio processing — called by onAudioReady (IAudioCallback).
     * Contains all DSP: oscillators, voices, effects, looper, output stage.
     * RT-safe: No locks, no allocations, no syscalls.
     */
    watermelon_audio::IAudioCallback::Result processAudioBlock(float* audioData, int32_t numFrames);

    // ========== RENDER SUB-METHODS (Step 8 decomposition) ==========

    /** Handle audio output when engine is not in Running state */
    watermelon_audio::IAudioCallback::Result handleNotRunning(float* output, int32_t numFrames);

    /** Render INPUT_FX mode: input through effect chain */
    void renderInputFx(float* output, int32_t numFrames);

    /** Bloque sin fuente: buffer temporal en cero y por la cadena y el looper (REQ-065 D5/D27) */
    void renderSilentBlock(float* output, int32_t numFrames,
                           float monitorGainStart = 1.0f, float monitorGainEnd = 1.0f,
                           bool fadeDownstream = false);

    /** Render SOUNDFONT mode: SoundFont engine + arp + effects */
    void renderSoundFont(float* output, int32_t numFrames);

    /** Render VOICE_SYSTEM mode: polyphonic voices + effects */
    void renderVoiceSystem(float* output, int32_t numFrames);

    /** Render SINGLE_TOUCH mode: oscillator/engine + arp + effects */
    void renderSingleTouch(float* output, int32_t numFrames,
                           int cachedEngineType, size_t cachedOscIndex,
                           bool cachedHasActiveModulator, size_t cachedModIndex);

    /**
     * Procesa la fuente de UN slot del dual touch (engine o, en Classic, el
     * oscilador primario/secundario) en @p dst, con @p freq / @p amp, y lo
     * cuenta en la sonda del slot. Thread de audio (REQ-052).
     */
    void renderDualSlotSource(int slot, SynthEngine* engine, size_t oscIndex,
                              float* dst, int32_t numFrames, float freq, float amp);

    /** Render DUAL_TOUCH mode: two oscillators + mix + effects */
    void renderDualTouch(float* output, int32_t numFrames,
                         const TouchState& dualTouchState,
                         int cachedEngineType, size_t cachedOscIndex,
                         bool cachedHasActiveModulator, size_t cachedModIndex);

    /**
     * Read this block's monitored input ONCE, into mMonitoringBuffer.
     *
     * There are two consumers — the vocoder modulator and the MIX sum — and the
     * monitoring ring is single-consumer. While each read for itself, whichever
     * ran second got whatever the first had left, so MIX monitoring was starved
     * by the vocoder feed on every block that had exactly one block of input
     * queued. One read, one snapshot, both consumers off it.
     */
    void captureMonitoringBlock(InputNode* inputNode, int32_t numFrames,
                                bool hasInputMonitoring);

    /** Handle MIX mode monitoring: mix input with oscillator output */
    void handleMixMonitoring(float* output, int32_t numFrames,
                             bool oscillatorEnabled, bool hasInputMonitoring);

    /**
     * Instrument bus: DC block + effects + fade + synth volume + looper.
     *
     * Deliberately NOT the master volume and NOT the output protection: both of
     * those belong to the whole mix, which does not exist yet at this point —
     * the monitored input is summed after every render path has returned. See
     * applyMasterAndProtectOutput().
     */
    void applyEffectsAndLooper(float* output, int32_t numFrames,
                               float monitorGainStart = 1.0f, float monitorGainEnd = 1.0f,
                               bool fadeDownstream = false);

    /**
     * REQ-065 D22 — rampa del fader de monitoreo de ESTE bloque, una vez por bloque. Lee el
     * volumen del nodo y rampea desde el del bloque anterior (como `mSynthVolumePrev`).
     * Con el monitoreo apagado sigue el volumen sin rampa: encender no hace un fade-in.
     */
    void beginMonitorFader(InputNode* inputNode, bool monitoringEnabled);

    /**
     * The tail of every block: master volume, then the output protection chain,
     * each exactly once and on the signal that actually leaves.
     */
    void applyMasterAndProtectOutput(float* output, int32_t numFrames);

    /** Pass this block's monitored input to the vocoder as its modulator */
    void feedVocoderModulator();

    // Legacy Oboe stream (shared_ptr for safe lifetime management)
    // Only used when mUseBackendManager is false (direct Oboe path)
    std::shared_ptr<oboe::AudioStream> mStream;

    /**
     * El candado que protege el PUNTERO `mStream`, no el stream (REQ-045, M5).
     *
     * `mStream` lo escriben `start()` y `stop()` —los dos con `mStateMutex` tomado— en
     * cinco lugares (`openStream` y cuatro `reset()`), y lo leia `getStreamInfo()` SIN
     * ninguna sincronizacion, desde el poller de la UI. Un `reset()` concurrente con esa
     * lectura es un use-after-free: es la misma clase que `OboeBackend.cpp:93-100`
     * documenta como bug ya pagado del lado del backend.
     *
     * 🔴 Y el TSan de Linux NO lo puede ver, porque todo esto vive bajo
     * `#if WMA_HAS_OBOE`: el camino que shippea en Android es justo el que ningun
     * sanitizer del CI compila.
     *
     * Es un mutex de CONTROL, y **desde REQ-045.1 jamas entra al hilo de audio** — antes
     * NO era cierto del todo: `currentSampleRate()` (que es RT: esta declarado en
     * `scripts/rt-coverage-baseline.txt`, la alcanza `captureMonitoringBlock`) llamaba a
     * `getStreamInfo()`, y con `mUseBackendManager == true` pero `BackendManager` sin
     * correr, esa llamada caia a la rama legacy de `getStreamInfo()`, que SI toma este
     * mutex via `legacyStream()`. `check-rt-safety.py` no lo veia porque `getStreamInfo`
     * resuelve a mas de una definicion y el walker no sigue una llamada ambigua.
     *
     * Ahora `currentSampleRate()` no llama mas a `queryStreamInfo()`: lee `mStreamSampleRate`
     * (un atomic) y nada mas — nunca este mutex, y desde MINI-033 tampoco los de
     * `BackendManager`. El orden de toma sigue siendo `mStateMutex` -> `mStreamMutex`; los
     * lectores de control (`queryStreamInfo()`, no RT) toman solo este.
     *
     * 🔴 MINI-033 cerro lo que este bloque declaraba como deuda: con
     * `mUseBackendManager == true` y el manager CORRIENDO, `currentSampleRate()` tomaba
     * ADEMAS `BackendManager::mMutex` (via `isRunning()` + el `getStreamInfo()` de
     * `BackendManager`) y, anidado, el `mStreamInfoMutex` del backend activo — dos mutex
     * en cada bloque de captura, desde c1f822d (2026-07-22). **Ninguna rama del camino RT
     * toma un lock ya.** Y para que reintroducirlo sea ROJO y no una nota en prosa, los dos
     * `getStreamInfo` de la cadena se renombraron a nombres unicos en el arbol
     * (`AudioEngine::queryStreamInfo`, `BackendManager::activeStreamInfo`): el walker de
     * `check-rt-safety.py` solo sigue lo que resuelve a UNA definicion, y era esa
     * ambiguedad la que lo dejaba ciego.
     */
    mutable std::mutex mStreamMutex;

    /**
     * El sample rate del stream que el motor tiene ABIERTO, o 0 si no hay
     * (REQ-045 M5 para el camino Oboe; generalizado a los dos caminos por MINI-033).
     *
     * 🔴 ES EL UNICO RUNG DE ARRIBA DE `currentSampleRate()`, que es RT: esta declarado
     * en `scripts/rt-coverage-baseline.txt` y lo llama `captureMonitoringBlock` en cada
     * bloque de captura. Existe para que esa funcion conteste **sin tocar `mStream` ni
     * `BackendManager`**, que era lo que le costaba dos mutex anidados por bloque.
     *
     * Escritores, todos en el hilo de CONTROL y todos con `mStateMutex` tomado salvo el
     * hook (que el contrato de `IAudioBackend` declara no-RT):
     *   - `start()`, camino Oboe directo: el rate del stream recien abierto;
     *   - `start()`, camino `BackendManager`: el `actualRate` que negocio el device, justo
     *     despues de `manager.start()` — **se haya podido re-preparar el DSP o no**
     *     (R-MOT-1: si el quiesce de REQ-006.1 falla el DSP queda al rate viejo, pero lo
     *     que el stream corre es este, y es lo que el flag de mismatch y el largo de los
     *     fades necesitan);
     *   - `onStreamConfigChanged()`: el unico hook de cambio de rate en caliente;
     *   - `0` en `stop()` y en `rollbackFailedStart()`, ANTES de soltar el stream.
     *
     * **El costo, declarado y aprobado**: un cambio de stream que nadie notifica
     * —`BackendManager::selectBackend()` desde el fallback de USB, `reopenOnce()`— deja
     * aca el valor viejo, porque ninguno de esos caminos dispara `onStreamConfigChanged`.
     * Es exactamente el mismo estado en que queda el DSP, asi que para el RT no abre una
     * clase nueva: el rate que ve coincide con el rate al que esta PREPARADO el motor,
     * que es lo que un fade y el flag de mismatch necesitan.
     *
     * 🔴 **Lo que NO se puede servir desde aca es el control.** Cualquier cosa que
     * PREPARE algo con el rate (`loadSoundFont*`, el buffer recomendado) tiene que ver el
     * rate de AHORA, y para eso esta `controlSampleRate()`, que pregunta en vivo. Colapsar
     * los dos lectores en este atomic fue el primer intento de MINI-033 y un review lo
     * refuto con el escenario del DAC USB desconectado: el SoundFont quedaba ≈ +1,47
     * semitonos arriba, sin un solo rojo. Tras el arreglo, el unico consumidor que se
     * queda con el rate viejo ante un switch no notificado es `hasSampleRateMismatch()`,
     * un flag de DIAGNOSTICO sin llamadores de produccion.
     *
     * **Concurrencia de los escritores.** Todos serializan contra `mStateMutex` salvo el
     * hook, que no lo toma. Hoy eso no puede competir con `stop()` porque ningun backend
     * del arbol dispara `onStreamConfigChanged` (deuda de REQ-006): el hook solo lo
     * llaman los tests. Si algun dia un backend lo dispara de verdad, el orden
     * hook-contra-`stop()` queda indefinido y el atomic puede quedar con el rate de un
     * stream ya soltado — un rate viejo, nunca basura (es un `int32_t` atomico). El
     * arreglo entonces NO es un lock en el camino RT: es que el hook tome `mStateMutex`,
     * como el resto.
     */
    std::atomic<int32_t> mStreamSampleRate{0};

    // Opaque pointer to Oboe callback adapter (defined in AudioEngine.cpp)
    // Using void* + custom deleter to avoid incomplete type issue with unique_ptr
    struct OboeAdapterDeleter { void operator()(void* p) const; };
    std::unique_ptr<void, OboeAdapterDeleter> mOboeAdapter;

    // Estado del motor (atomic para transiciones thread-safe)
    std::atomic<EngineState> mState{EngineState::Stopped};

    // Mutex para proteger operaciones de start/stop
    std::mutex mStateMutex;

    // Condición para esperar que callbacks terminen
    std::condition_variable mStopCondition;

    // Contador de callbacks activos (para sincronización en stop)
    std::atomic<int> mActiveCallbacks{0};

    // REQ-006.1 — la compuerta del quiesce de re-configuración.
    //
    // `configureComponentsWithSampleRate()` re-prepara medio motor —engines,
    // buffers de los nodos, ring de pre-roll, looper— y eso ALOCA: reasigna la
    // `DelayLine` de Karplus-Strong, hace `resize()` del buffer de Granular y
    // `setSize()` de cuatro buffers de nodo. El thread de audio lee esas mismas
    // estructuras.
    //
    // Mientras está en `true` el callback sale temprano y en silencio SIN tocar
    // nada de eso. La lee el thread de audio; la escribe el de control.
    std::atomic<bool> mEnginesReconfiguring{false};

    // ========== OSCILLATOR BANK (Phase 1E) ==========
    // Owns classic oscillators (primary + dual-touch) and signal modulators
    OscillatorBank mOscBank;

    // Cadena de efectos
    EffectChain mEffectChain;

    // Pending request for EffectChain state reset. Set by UI / JNI
    // thread via requestResetEffectChain(); serviced by the audio
    // thread at the top of onAudioReady() before any effect processing
    // runs for the block. Used on chaos_pad → input_fx transitions to
    // stop stale reverb tails / delay feedback from bleeding into the
    // first blocks of mic processing.
    std::atomic<bool> mResetEffectChainPending{false};

    // ========== OUTPUT STAGE (Phase 1E) ==========
    // DC blocker, limiter, soft clipper, ditherer + scratch buffer
    OutputStage mOutputStage;

    // Perfil de salida (REQ-055 S12). `mOutputProfileSeen` es del thread de audio y de nadie mas:
    // al ver MASTER por primera vez en una racha, el master arranca de cero (no suena lo que quedo
    // en su linea de retardo de la ultima vez).
    wm::MasterStage mMasterStage;
    std::atomic<int> mOutputProfile{0};
    int mOutputProfileSeen{0};
    // El bus «Espacio» lo posee el motor (el looper guarda un puntero): nunca se libera con el RT vivo.
    std::mutex mSongBusMutex;
    std::unique_ptr<wm::ISongSpaceBus> mSongBus;

    // ========== WAVEFORM CAPTURE (RT-Safe, Phase 1E) ==========
    WaveformCapture mWaveformCapture;  // RT-safe double-buffered waveform

    // Gestión de volumen y fade
    std::atomic<float> mMasterVolume{1.0f};

    // Nivel del instrumento: synth + FX, NO los loops. Se aplica junto al ramp
    // del fade en applyEffectsAndLooper, que es el único punto de la cadena con
    // esa semántica ya establecida y documentada.
    //
    // `mSynthVolumePrev` es estado del thread de audio y de nadie más: guarda el
    // valor del bloque anterior para rampear entre bloques en vez de saltar, que
    // es lo que evita el zipper noise. No es atómico a propósito — sólo lo toca
    // applyEffectsAndLooper.
    std::atomic<float> mSynthVolume{1.0f};
    float mSynthVolumePrev{1.0f};

    // Fader del volumen de monitoreo (REQ-065 D22), estado del thread de audio. `Prev` es el valor
    // del bloque anterior; Start/End la rampa del bloque en curso (beginMonitorFader).
    // `Primed`: `Prev` lo puso un bloque real con nodo. Sin eso (arranque, o el bloque anterior sin
    // nodo) la rampa no tiene de donde partir y se ceba con el volumen actual.
    float mMonitorVolumePrev{1.0f};
    bool mMonitorVolumePrimed{false};
    float mMonitorFaderStart{1.0f};
    float mMonitorFaderEnd{1.0f};

    FadeController mFadeCtrl;  // Phase 1E: Extracted fade/pause management

    // IMPROVED: Contador de errores en callback (Fase 1.4)
    std::atomic<int> mCallbackErrorCount{0};

    // IMPROVED: Versión del estado para sincronización Kotlin ↔ C++ (Fase 2.1.3)
    std::atomic<uint64_t> mStateVersion{0};

    // IMPROVED: Manejo de errores de stream (Fase 2.1.4)
    std::atomic<bool> mStreamError{false};
    std::atomic<int> mLastStreamErrorCode{0};
    std::atomic<int> mLastXRunCount{0};  // For XRun (underrun/overrun) monitoring
    std::unique_ptr<std::thread> mRecoveryThread;

    // Deferred-stop worker for stopWithFade(). Owned (not detached) so the
    // destructor can join it — a detached thread could outlive the engine and
    // call stop() on freed memory. Touched only from control threads.
    std::unique_ptr<std::thread> mStopFadeThread;
    std::atomic<bool> mStopFadeCancel{false};

    // REQ-050 S2 (D8): hay un stopWithFade() con su rampa en curso. Un segundo stop
    // con fade lo encuentra en true y NO re-arma la rampa (antes volvía a 1.0). Lo
    // baja el worker justo antes de su stop(), o quien lo cancela.
    std::atomic<bool> mStopFadePending{false};
    // Serializa el manejo de mStopFadeThread entre threads de control: dos
    // stopWithFade() concurrentes se pisaban el unique_ptr. El worker NO lo toma (sólo
    // llama a stop(), que toma mStateMutex), así que joinearlo con éste tomado no
    // puede deadlockear.
    std::mutex mStopFadeMutex;

    /**
     * REQ-050 S2: recoge el worker de stopWithFade() si ya terminó, está en su stop()
     * final, o quedó huérfano (el motor ya está Stopped por otro camino). Con un fade
     * en curso no hace nada. Requiere mStopFadeMutex tomado y mStateMutex NO tomado.
     */
    void reapStaleStopFadeWorker();

    // IMPROVED: Manejo de memoria insuficiente (Fase 2.2.3)
    std::atomic<bool> mInitializationFailed{false};

    // WD-2.1 — arrancado sin backend: el llamador es dueno del reloj.
    std::atomic<bool> mOfflineMode{false};
    std::atomic<int> mOfflineMaxBlockFrames{0};
    bool mUsingReducedBuffers{false};

    // ========== DIAGNOSTICO RT (WD-1.1) ==========
    //
    // Reemplazan a los logs que vivian adentro del callback. Cada uno conserva
    // la informacion que su log daba, al costo de un fetch_add relajado. Los
    // lee WD-5.1 para armar el WmaDiagnostics de la C API; hasta entonces se
    // leen desde un test o un debugger.
    wma::RtCounter mCallbackBlocks;        ///< bloques procesados, total
    wma::RtCounter mUsbDirectBlocks;       ///< bloques por el fast-path USB INPUT_FX
    wma::RtCounter mUsbFedBlocks;          ///< bloques de USB empujados al InputNode
    wma::RtCounter mNotRunningBlocks;      ///< callbacks con el motor no-Running
    wma::RtCounter mBufferOverflowBlocks;  ///< numFrames excedio el scratch pre-alocado
    wma::RtCounter mCallbackExceptions;    ///< excepciones atrapadas en el callback

    // El smoke de device leia el "SAMPLE RATE MISMATCH!" de logcat para
    // distinguir "el mic glitchea" de "el mic no esta conectado". Un flag
    // consultable es estrictamente mejor que grepear un log: no depende de un
    // build de debug ni de que el mensaje no cambie de texto.
    std::atomic<bool> mSampleRateMismatch{false};

    /// true en cuanto un backend informa la config del stream de ENTRADA. Desde
    /// ahi, los cambios del de SALIDA dejan de tocar el rate de captura: son dos
    /// streams distintos y el de entrada es el que manda sobre la entrada.
    std::atomic<bool> mHasInputStreamConfig{false};
    std::atomic<int> mLastInputSampleRate{0};

    /// El rate de captura que informo el backend, guardado POR EL MOTOR y no
    /// solo empujado al nodo.
    ///
    /// Hace falta porque el nodo puede llegar DESPUES del cambio de config: el
    /// afinador engancha el suyo cuando el usuario abre el afinador, que es
    /// mucho despues de que el stream se negocio. Sin esto, ese nodo nace
    /// diciendo "no se a que rate capturo" y no hay nada que se lo diga hasta
    /// el proximo cambio de configuracion — que puede no llegar nunca.
    std::atomic<int> mCaptureStreamSampleRate{0};

    // ========== DUAL TOUCH SUPPORT (Phase 1E — delegated to DualTouchManager) ==========
    DualTouchManager mDualTouch;

    // ========== INPUT NODE INTEGRATION (Full-Duplex Monitoring) ==========

    // shared_ptr al InputNode para monitoring (puede ser nullptr)
    // Uses mutex for safe access from UI thread, audio callback makes local copy
    // WD-1.3 — el DUEÑO, y sólo lo toca el thread de control.
    //
    // Antes el callback copiaba este shared_ptr bajo try_lock. El try_lock era
    // defendible; la copia no. `IAudioBackend.h:186` la prohíbe explícitamente,
    // y el costo del refcount es lo de menos: si el thread de UI llamaba
    // setInputNode(nullptr) y soltaba su referencia mientras el thread de audio
    // tenía la última, **el destructor del InputNode corría en el thread de
    // audio** — liberando dos LockFreeRingBuffer de 96.000 floats cada uno, dos
    // std::vector, y cerrando el stream de captura por BackendAdapterDeleter.
    // Un free() más un teardown de dispositivo adentro del deadline.
    std::shared_ptr<InputNode> mInputNode;
    mutable std::mutex mInputNodeMutex;

    // Lo que lee el thread de audio: un puntero crudo, sin lock y sin refcount.
    // Lo publica setInputNode() bajo mInputNodeMutex; apunta adentro de
    // mInputNode, que lo mantiene vivo.
    std::atomic<InputNode*> mInputNodeRt{nullptr};

    // Nodos cuyo drenaje no se pudo confirmar. Se FILTRAN a propósito: llegar
    // acá significa que el thread de audio lleva cientos de ms sin cerrar un
    // bloque, o sea que el audio ya está roto. Filtrar unos KB es estrictamente
    // preferible a un use-after-free sobre una llamada virtual.
    std::vector<std::shared_ptr<InputNode>> mUndrainedInputNodes;

    /**
     * @brief Espera a que no quede ningún callback de audio en vuelo.
     * @return false si venció el timeout (el thread de audio no cerró un bloque).
     *
     * Thread de control. Es la misma barrera que usa stop(); se factoriza acá
     * porque el retiro del InputNode necesita exactamente la misma garantía.
     */
    bool waitForCallbackDrain(std::chrono::milliseconds timeout);

    /**
     * @brief Como el de arriba, pero SIN tomar `mStateMutex`.
     *
     * REQ-006.1. Existe porque `configureComponentsWithSampleRate()` necesita
     * drenar y a veces se la llama con `mStateMutex` YA TOMADO: `start()` lo
     * agarra en su primera línea. Usar `waitForCallbackDrain()` ahí es un
     * deadlock directo — el thread de control se esperaría a sí mismo.
     *
     * El precio es polling en vez de la condition variable. Es aceptable: sólo
     * corre en un cambio de sample rate, que es un evento raro, y el bucle tiene
     * deadline.
     */
    bool spinForCallbackDrain(std::chrono::milliseconds timeout);

    /**
     * @brief RAII del quiesce: cierra la compuerta, drena, y la abre al salir.
     *
     * Va por RAII y no por dos llamadas sueltas porque
     * `configureComponentsWithSampleRate()` tiene salidas tempranas: dejar la
     * compuerta cerrada por una de ellas enmudecería el motor para siempre.
     */
    class ReconfigureQuiesce {
    public:
        ReconfigureQuiesce(AudioEngine& engine, std::chrono::milliseconds timeout);
        ~ReconfigureQuiesce();
        ReconfigureQuiesce(const ReconfigureQuiesce&) = delete;
        ReconfigureQuiesce& operator=(const ReconfigureQuiesce&) = delete;

        /// false = el thread de audio no cerró su bloque a tiempo.
        bool drained() const { return mDrained; }

    private:
        AudioEngine& mEngine;
        bool mDrained;
    };

    // Buffer pre-alocado para monitoring (RT-safe). Lo llena
    // captureMonitoringBlock() una vez por callback, y de ahí leen sus DOS
    // consumidores: el modulador del vocoder y la suma de MIX.
    std::vector<float> mMonitoringBuffer;

    // Frames válidos que dejó captureMonitoringBlock() en mMonitoringBuffer para
    // este bloque. Sólo lo tocan el callback y sus submétodos, así que no
    // necesita ser atómico.
    int mMonitoringFramesRead{0};

    // Downmix mono de mMonitoringBuffer para el vocoder. Vive aparte porque el
    // downmix se escribía ENCIMA del buffer compartido, y ahora ese buffer tiene
    // un segundo consumidor que necesita los datos estéreo intactos.
    std::vector<float> mVocoderMonoBuffer;

    // El rate del render offline (REQ-015), 0 fuera de el. Lo escribe SOLO
    // `startOffline()` y lo lee SOLO `currentSampleRate()`, como rung intermedio
    // de su cadena de resolucion.
    //
    // MINI-007 lo renombro de `mPreferredSampleRate`: con un setter publico que
    // ningun consumidor podia alcanzar, "preferido" nombraba una capacidad que no
    // existia. `stop()` limpia `mOfflineMode` pero NO este campo, asi que despues
    // de un render offline queda el ultimo valor — es el comportamiento previo,
    // solo visible con nada corriendo, y el proximo `startOffline()` lo pisa.
    std::atomic<int> mOfflineSampleRate{0};

    // ========== MODE SYSTEM (Stage 3) ==========

    // Controla si el oscilador debe renderizar (false en modo INPUT_FX)
    std::atomic<bool> mOscillatorEnabled{true};

    // ========== MIXER NODE INTEGRATION (Phase 3.1) ==========
    // MixerNode for proper level management and crossfade in MIX mode
    std::unique_ptr<MixerNode> mMixerNode;

    // ========== OSCILLATOR NODE (Phase 3.2) ==========
    // OscillatorNode wraps oscillator + modulator system as AudioNode.
    // Driven directly from the render methods — the AudioGraph it was once
    // meant to feed is gone.
    std::unique_ptr<OscillatorNode> mOscillatorNode;

    // ========== EFFECT CHAIN NODE (Phase 3.3) ==========
    // EffectChainNode wraps EffectChain as AudioNode with wet/dry mix.
    // Same as above: driven directly, not through a graph.
    std::unique_ptr<EffectChainNode> mEffectChainNode;

    // ========== BACKEND MANAGER (USB Audio Phase 1) ==========
    // Feature flag to use BackendManager instead of direct Oboe stream
    // When enabled, AudioEngine delegates stream lifecycle to BackendManager.
    //
    // Defaults false on Android to preserve the shipping behaviour (the direct
    // Oboe path), and true everywhere else, where that path does not exist and
    // BackendManager is the only way to open a stream.
#if defined(__ANDROID__)
    std::atomic<bool> mUseBackendManager{false};
#else
    std::atomic<bool> mUseBackendManager{true};
#endif

    // El manager propio (REQ-055 S2); nullptr = el global. Ver setBackendManager().
    watermelon_audio::BackendManager* mBackendManager = nullptr;
    watermelon_audio::BackendManager& ownBackendManager() const;

    /**
     * Reseteo EXPLICITO del estado de la cadena al iniciar un render offline
     * (REQ-055 S2, ADR-0008 §2): colas de reverb/delay, fases de LFO y osciladores,
     * generadores aleatorios, voces, estado de los engines y del arpegiador. Lo
     * llama `startOffline()` despues de preparar y antes de publicar Running: sin
     * thread de audio en un motor offline, no hay nadie con quien carrerear.
     */
    void resetChainForOfflineRender();

    // Pre-allocated AudioBuffers for node-based processing
    AudioBuffer mOscillatorBuffer;  // Oscillator output (non-interleaved)
    AudioBuffer mInputBuffer;       // Input monitoring (non-interleaved)
    AudioBuffer mMixerOutputBuffer; // Mixer output (non-interleaved)
    AudioBuffer mEffectOutputBuffer; // Effect chain output (non-interleaved)

    // ========== GLOBAL BPM (KORG FX) ==========
    std::atomic<float> mBpm{120.0f};           ///< Global BPM for tempo-synced effects
    // El "ultimo BPM propagado" vive en EffectChain::mLastBpm, que es quien de
    // verdad decide si hay que reenviar (EffectChain.cpp:412). La copia que
    // habia aca no se leia ni se escribia desde ningun lado.

    // ========== ARPEGGIATOR (Phase 7) ==========
    ArpSequencer mArpSequencer;
    int mArpSfPrevMidiNote{-1};  // audio thread only — tracks last SoundFont note for clean noteOff

    // ========== AUDIO LOOPER (Phase 11) ==========
    AudioLooper mAudioLooper;
    // Event dispatcher: owned by AudioEngine, lifetime tied to engine.
    // Started in ctor (after wiring into mAudioLooper), stopped+joined in dtor.
    wm::LooperEventDispatcher mLooperEventDispatcher;
    Transport mTransport;
    PreRollRing mPreRollRing;

    // ========== SYNTH ENGINE SYSTEM (Phase 6, Phase 1E — extracted to SynthEngineDispatcher) ==========
    SynthEngineDispatcher mEngineDispatcher;

    // ========== VOICE SYSTEM (Phase 2 - Polyphonic Voices) ==========
    // VoiceManager coordinates trigger sources and voice pool
    // Feature flag allows gradual migration from dual touch
    std::unique_ptr<voice::VoiceManager> mVoiceManager;
    std::atomic<bool> mUseVoiceSystem{false};  // Feature flag for migration

    /**
     * @brief Intenta transicionar a un nuevo estado
     * @return true si la transición fue válida y se realizó
     *
     * Validaciones:
     * - Stopped -> Starting (OK)
     * - Starting -> Running (OK)
     * - Running -> Stopping (OK)
     * - Stopping -> Stopped (OK)
     * - Cualquier otra transición es rechazada
     */
    bool transitionToState(EngineState newState);

    /**
     * Deshace un start que ya había pasado a Running y falló después.
     *
     * Existe porque `Running -> Stopped` NO es una transición válida —desde
     * Running la tabla sólo admite Stopping—, así que el rollback directo se
     * descartaba en silencio y dejaba el motor informando Running sin stream.
     */
    void rollbackFailedStart();

    /**
     * @brief Calcula el volumen actual considerando fade y master volume
     * @return Volumen final a aplicar (0.0 - 1.0)
     */
    float calculateCurrentVolume();

    // processFadeBlock and cancelPendingFade moved to FadeController (Phase 1E)

    /**
     * @brief Incrementa la versión del estado (Fase 2.1.3)
     * Debe llamarse cada vez que cambia el estado del motor
     */
    void incrementStateVersion() {
        mStateVersion.fetch_add(1, std::memory_order_release);
    }

    // mixDualTouchSignals moved to DualTouchManager::mixSignals (Phase 1E)

    /**
     * @brief Configure all audio components with the given sample rate
     * @param sampleRate Sample rate in Hz
     *
     * Called during start() to configure oscillators, modulators, effects,
     * nodes, and other components with the stream's sample rate.
     *
     * MINI-034 — un @p sampleRate **no positivo** NO prepara: conserva la
     * configuracion anterior y lo registra, igual que un quiesce que no drena.
     * La guarda vive aca, en el primitivo, no en los llamadores.
     */
    void configureComponentsWithSampleRate(int sampleRate, int maxBlockSize = 4096);

public:
    // ========== GETTERS DE ESTADO PARA JNI ==========

    /**
     * @brief Obtiene el estado actual del motor (para JNI)
     * @return Código de estado: 0=Stopped, 1=Starting, 2=Running, 3=Stopping
     */
    int getEngineState() const {
        return static_cast<int>(mState.load(std::memory_order_acquire));
    }

    /**
     * @brief Verifica si el motor está pausado
     */
    bool getIsPaused() const {
        return mFadeCtrl.isPaused();
    }

    /**
     * @brief Obtiene el volumen maestro actual
     */
    float getMasterVolume() const {
        return mMasterVolume.load(std::memory_order_acquire);
    }

    /**
     * @brief Obtiene el nivel del instrumento (synth + FX, sin loops).
     */
    float getSynthVolume() const {
        return mSynthVolume.load(std::memory_order_acquire);
    }

    /**
     * @brief Obtiene el volumen de fade actual
     */
    float getCurrentFadeVolume() const {
        return mFadeCtrl.getCurrentFadeVolume();
    }

    /**
     * @brief Obtiene el volumen target del fade
     */
    float getTargetFadeVolume() const {
        return mFadeCtrl.getTargetFadeVolume();
    }

    /**
     * @brief Verifica si hay un fade en progreso
     */
    bool getIsFading() const {
        return mFadeCtrl.isFading();
    }

    /**
     * @brief Obtiene el progreso del fade (0.0 - 1.0)
     */
    float getFadeProgress() const {
        return mFadeCtrl.getFadeProgress();
    }

    /**
     * @brief Obtiene la versión actual del estado (Fase 2.1.3)
     * @return Contador de versión que se incrementa con cada cambio de estado
     *
     * Usado para detectar desincronización entre Kotlin y C++
     */
    uint64_t getStateVersion() const {
        return mStateVersion.load(std::memory_order_acquire);
    }

    /**
     * @brief Verifica si hay un error de stream activo (Fase 2.1.4)
     */
    bool hasStreamError() const {
        return mStreamError.load(std::memory_order_acquire);
    }

    /**
     * @brief Obtiene el código del último error de stream (Fase 2.1.4)
     * @return Código de error Oboe (0 si no hay error)
     */
    int getLastStreamErrorCode() const {
        return mLastStreamErrorCode.load(std::memory_order_acquire);
    }

    /**
     * @brief Limpia el flag de error de stream (Fase 2.1.4)
     */
    void clearStreamError() {
        mStreamError.store(false, std::memory_order_release);
        mLastStreamErrorCode.store(0, std::memory_order_release);
    }

    /**
     * @brief Obtiene información del stream (thread-safe)
     * @param[out] sampleRate Sample rate del stream (-1 si no hay stream)
     * @param[out] bufferSize Buffer size en frames (-1 si no hay stream)
     * @param[out] latencyMillis Latencia estimada en ms (-1 si no hay stream)
     * @return true si hay un stream activo
     */
    /**
     * @brief Gets stream info (sample rate, buffer size, latency).
     * Works with both legacy Oboe path and BackendManager path.
     *
     * @warning Lector de CONTROL: toma `BackendManager::mMutex` (rama BackendManager) o
     *          `mStreamMutex` via `legacyStream()` (rama legacy). **No se puede llamar
     *          desde el hilo de audio** — para el rate está `currentSampleRate()`, que
     *          lee un atomic. El nombre es único en el árbol a propósito (MINI-033):
     *          como `getStreamInfo()` tiene muchas definiciones, el walker de
     *          `check-rt-safety.py` no seguía la llamada y el lock quedaba invisible.
     */
    bool queryStreamInfo(int32_t& sampleRate, int32_t& bufferSize, double& latencyMillis) const;

    /**
     * @brief Lo mismo, más los canales y el modo de latencia del stream ABIERTO
     *        (REQ-045, D10).
     *
     * Existe aparte y no cambia la firma de arriba porque el header de la C API
     * sólo puede **sumar** (compatibilidad en fuente para C), y por lo mismo
     * `wma_get_stream_info_ex` es una función nueva y no un parámetro más.
     *
     * @param[out] channelCount canales del stream (0 si no hay stream)
     * @param[out] lowLatency   -1 desconocido / 0 no / 1 sí. Core Audio no tiene
     *             cómo contestarlo y devuelve desconocido a propósito: derivarlo
     *             del buffer sería volver a inventar el valor, que es el defecto.
     * @return true si hay un stream activo
     */
    bool getStreamInfoEx(int32_t& sampleRate, int32_t& bufferSize, double& latencyMillis,
                         int32_t& channelCount, int32_t& lowLatency) const;

private:
    /**
     * @brief Suelta el stream Oboe legacy, limpiando primero el rate publicado (M5).
     *
     * Toma `mStreamMutex`, y **siempre** se la llama con `mStateMutex` ya tomado. El
     * parametro `std::nullptr_t` existe para que la llamada se lea como la asignacion que
     * reemplaza (`mStream.reset()`) y para que no haya una segunda forma de escribir el
     * puntero sin pasar por aca.
     */
    void setLegacyStream(std::nullptr_t);

    /** @brief El stream Oboe legacy, leido UNA vez bajo `mStreamMutex` (M5). */
    std::shared_ptr<oboe::AudioStream> legacyStream() const;

public:

    /**
     * @brief El rate con el que `start()` pre-configura los componentes ANTES de
     *        que el device negocie.
     *
     * Es publico porque los tests de coercion (AC-006.1 y AC-006.2) dependen de
     * el: producen coercion negociando un rate DISTINTO de este, y si los dos
     * coincidieran no habria coercion que probar.
     *
     * 🔴 Y eso pasaba en silencio. MEDIDO en MINI-007: con este valor puesto en
     * 44100 —el mismo que negocia el fake— los dos tests siguen VERDES y la suite
     * entera da 1169/1169, sin ejercer una sola vez el camino que existen para
     * cubrir. El `static_assert` de `test_rate_reconfiguration.cpp` convierte ese
     * acoplamiento en un error de compilacion en vez de un comentario.
     */
    static constexpr int kPreNegotiationSampleRate = 48000;

    /**
     * @brief El rate que el motor RECUERDA del stream. **Para el hilo RT.**
     *
     * Resolves in order: `mStreamSampleRate` —el rate del stream que el motor abrió, por
     * cualquiera de los dos caminos— → the offline render rate (`startOffline`, its only
     * writer) → 48000. Never returns <= 0.
     *
     * Use this instead of reaching for mStream directly. Call sites that did
     * `mStream ? mStream->getSampleRate() : 0` silently returned 0 on the
     * BackendManager path, because there mStream is always null — which is how
     * the fade in stopWithFade came to be skipped entirely.
     *
     * 🔴 **ES RT-SAFE Y TIENE QUE SEGUIR SIÉNDOLO** (MINI-033). Este bloque decía
     * exactamente lo contrario —"Not RT-safe (may touch the backend); call from control
     * threads only"— y era falso en las dos mitades: la llama `captureMonitoringBlock`
     * desde el hilo de captura en cada bloque (está en
     * `scripts/rt-coverage-baseline.txt`), y tocar el backend era precisamente el
     * defecto, no el contrato. Hoy son tres lecturas atómicas y ningún lock. No le
     * agregues una llamada a `queryStreamInfo()`, a `controlSampleRate()` ni a
     * `BackendManager`: eso sale ROJO en `check-rt-safety.py`, y sale rojo porque esos
     * tres tienen nombres únicos en el árbol — ver el KDoc de `mStreamSampleRate`.
     *
     * 🔴 **Y NO ES EL QUE USA EL CONTROL.** Este RECUERDA, y por eso se queda con el rate
     * viejo cuando el backend cambia sin avisar (`BackendManager::selectBackend()` desde
     * el fallback de USB, `reopenOnce()`). Para cualquier cosa que se PREPARE con el rate
     * —`loadSoundFont*`, el tamaño de buffer recomendado, los fades— va
     * `controlSampleRate()`, que pregunta en vivo. Elegir mal acá no da un rojo: da un
     * SoundFont afinado ≈ +1,47 semitonos arriba, callado.
     */
    int currentSampleRate() const;

    /**
     * @brief El rate al que corre el stream AHORA. **Para el hilo de control.**
     *
     * Pregunta en vivo (`queryStreamInfo()`) y, si no hay stream que conteste, cae a la
     * misma cadena que `currentSampleRate()` (render offline → 48000). Never returns <= 0.
     *
     * Existe porque los dos lectores tienen restricciones OPUESTAS, y MINI-033 lo
     * descubrió colapsándolos en uno: el RT no puede tomar locks, y el control no puede
     * quedarse con un valor viejo. `BackendManager::selectBackend()` —el camino del
     * fallback a Oboe cuando se desconecta un DAC USB en caliente— para el backend viejo
     * y arranca otro **sin disparar `onStreamConfigChanged`**, así que nada actualiza el
     * atomic; `reopenOnce()` igual. Un `loadSoundFont*` después de eso preparaba el
     * SoundFont al rate del device que ya no está.
     *
     * @warning Toma locks (`BackendManager::mMutex` y el del backend activo, vía
     *          `queryStreamInfo()`): **no se puede llamar desde el hilo de audio.** El
     *          nombre es único en el árbol a propósito, para que `check-rt-safety.py` vea
     *          la cadena y un RT que lo llame salga ROJO.
     */
    int controlSampleRate() const;

    /**
     * @brief Gets the legacy Oboe output stream (for benchmark/diagnostics only).
     * @return Pointer to AudioStream or nullptr if using BackendManager.
     * @note Will be removed once legacy Oboe path is eliminated.
     */
    oboe::AudioStream* getOutputStream() const;

    /**
     * @brief Verifica si la inicialización falló completamente (Fase 2.2.3)
     */
    bool hasInitializationFailed() const {
        return mInitializationFailed.load(std::memory_order_acquire);
    }

    /**
     * @brief Verifica si está usando buffers reducidos por memoria baja (Fase 2.2.3)
     */
    bool isUsingReducedBuffers() const {
        return mUsingReducedBuffers;
    }

    // ========== DIAGNOSTICO RT (WD-1.1) ==========
    //
    // Lo que antes salia por logcat desde adentro del callback. Se lee desde el
    // thread de control. WD-5.1 los agrega en el WmaDiagnostics de la C API.

    uint64_t getCallbackBlocks() const { return mCallbackBlocks.get(); }
    uint64_t getUsbDirectBlocks() const { return mUsbDirectBlocks.get(); }
    uint64_t getUsbFedBlocks() const { return mUsbFedBlocks.get(); }
    uint64_t getNotRunningBlocks() const { return mNotRunningBlocks.get(); }
    uint64_t getBufferOverflowBlocks() const { return mBufferOverflowBlocks.get(); }
    uint64_t getCallbackExceptions() const { return mCallbackExceptions.get(); }

    /// Conteo de xruns reportado por el backend. RT-safe: un store relajado.
    void publishXRunCount(int count) {
        mLastXRunCount.store(count, std::memory_order_relaxed);
    }
    int getXRunCount() const { return mLastXRunCount.load(std::memory_order_relaxed); }

    /**
     * @brief El sample rate del stream de entrada no coincide con el de salida.
     *
     * Reemplaza al log "SAMPLE RATE MISMATCH!" que el smoke de device leia de
     * logcat. Es la misma senal, consultable, y sin depender de un build de
     * debug ni de que el texto del mensaje no cambie.
     */
    bool hasSampleRateMismatch() const {
        return mSampleRateMismatch.load(std::memory_order_relaxed);
    }
    int getLastInputSampleRate() const {
        return mLastInputSampleRate.load(std::memory_order_relaxed);
    }

    /**
     * @brief Nodos de entrada cuyo drenaje no se pudo confirmar y se filtraron.
     *
     * Distinto de cero significa que un retiro venció su timeout: el thread de
     * audio pasó 250 ms sin cerrar un bloque. Es un síntoma, no un contador de
     * uso — en operación normal esto es cero siempre (WD-1.3).
     */
    size_t getUndrainedInputNodeCount() const {
        std::lock_guard<std::mutex> lock(mInputNodeMutex);
        return mUndrainedInputNodes.size();
    }

    // ========== VOICE SYSTEM (Phase 2 - Polyphonic Voices) ==========

    /**
     * @brief Enable or disable the polyphonic voice system
     * @param enable true to use voice system, false for legacy dual touch
     *
     * When enabled, multitouch uses VoiceManager instead of dual oscillators.
     */
    void enableVoiceSystem(bool enable) {
        bool wasEnabled = mUseVoiceSystem.load(std::memory_order_acquire);
        mUseVoiceSystem.store(enable, std::memory_order_release);

        // FIX: When disabling voice system, reset all active voices to
        // prevent hanging notes or residual voice state.
        if (!enable && wasEnabled && mVoiceManager) {
            mVoiceManager->reset();
        }

        incrementStateVersion();
    }

    /**
     * @brief Check if voice system is enabled
     * @return true if voice system is active
     */
    bool isVoiceSystemEnabled() const {
        return mUseVoiceSystem.load(std::memory_order_acquire);
    }

    /**
     * @brief Get the VoiceManager (for advanced configuration)
     * @return Pointer to VoiceManager or nullptr if not available
     */
    voice::VoiceManager* getVoiceManager() {
        return mVoiceManager.get();
    }

    /**
     * @brief Update multitouch state (for voice system)
     * @param touches Array of touch data
     * @param count Number of active touches (0-4)
     *
     * Replaces updateDualTouch when voice system is enabled.
     * Thread-safe: Can be called from UI thread.
     */
    void updateMultiTouch(const voice::TouchData* touches, int count);

    /**
     * @brief Get number of currently active voices
     * @return Active voice count (0 if voice system disabled)
     */
    int getActiveVoiceCount() const {
        if (mVoiceManager) {
            return mVoiceManager->getActiveVoiceCount();
        }
        return 0;
    }

    /**
     * @brief Set maximum number of voices
     * @param max Maximum voices (1-16)
     */
    void setMaxVoices(int max) {
        if (mVoiceManager) {
            mVoiceManager->setMaxVoices(max);
            incrementStateVersion();
        }
    }

    /**
     * @brief Set voice stealing strategy
     * @param strategy Strategy: 0=OLDEST, 1=QUIETEST, 2=SAME_NOTE, 3=LOWEST_PRIORITY
     */
    void setVoiceStealingStrategy(int strategy) {
        if (mVoiceManager && strategy >= 0 && strategy <= 3) {
            mVoiceManager->setStealingStrategy(static_cast<voice::StealingStrategy>(strategy));
            incrementStateVersion();
        }
    }

    // ========== CHORD SYSTEM (Phase 9C) — extracted to ChordHarmony.h ==========
    ChordHarmony mChordHarmony;

    // Delegate methods for backward compatibility (JNI / C API call these)
    void triggerChordNotes(const float* frequencies, int count, float amplitude, int oscillatorType) {
        mChordHarmony.triggerNotes(frequencies, count, amplitude, oscillatorType);
    }
    void updateChordNotes(const float* frequencies, int count, float amplitude) {
        mChordHarmony.updateNotes(frequencies, count, amplitude);
    }
    void releaseChordNotes() {
        mChordHarmony.releaseNotes();
    }
};
