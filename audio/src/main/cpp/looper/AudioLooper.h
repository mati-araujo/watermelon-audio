#pragma once

#include "TrackBuffer.h"
#include "WavFile.h"
#include "Limiter.h"
#include "PanLUT.h"
#include "LooperEventDispatcher.h"
#include "LooperStateEmitter.h"
#include "MetronomeClick.h"
#include "LooperExportTypes.h"
#include "TrackAnalysis.h"
#include "SongPlayer.h"
#include "SongSpaceBus.h"
#include "../dsp/SIMDUtils.h"
#include <algorithm>
#include <limits>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <thread>
#include "../platform/Logger.h"
#include "../platform/RtCounter.h"

#define LOOPER_LOG_TAG "Looper"
#define LOOPER_LOGD(...) wma::logMessage(wma::LogLevel::DEBUG, LOOPER_LOG_TAG, __VA_ARGS__)
#define LOOPER_LOGI(...) wma::logMessage(wma::LogLevel::INFO,  LOOPER_LOG_TAG, __VA_ARGS__)
#define LOOPER_LOGE(...) wma::logMessage(wma::LogLevel::ERROR, LOOPER_LOG_TAG, __VA_ARGS__)

// Offline WAV export/import lives in LooperExporter.{h,cpp} (friend of this
// class) so the ~500 lines of IO/resample code stay out of every consumer's TU.
namespace wm { class LooperExporter; }

/**
 * @class AudioLooper
 * @brief Multi-track audio looper for live performance
 *
 * Captures audio from the output stage and plays it back in a loop.
 * Supports up to 8 simultaneous tracks with independent volume/mute/pan.
 *
 * Architecture:
 * - process() is called from the audio thread callback (RT-safe)
 * - Control methods (prepare, start, stop, clear) called from UI thread
 * - Communication via std::atomic (no locks in audio thread)
 * - Each track has its own independent playhead and loop length
 * - Tracks can be played, paused, and deleted independently
 *
 * Memory:
 * - 48 MB hard cap across all tracks
 * - Buffers allocated lazily via prepareTrack()
 */
class AudioLooper {
public:
    // Compile-time hardware ceiling: internal arrays are sized to this so a
    // device tier can raise the active track count at runtime without a rebuild
    // (plan §3.2). MAX_TRACKS is kept as a back-compat alias (JNI / index bounds).
    static constexpr int MAX_TRACKS_HW = 16;
    static constexpr int MAX_TRACKS = MAX_TRACKS_HW;
    static constexpr int    DEFAULT_MAX_ACTIVE_TRACKS = 8;
    static constexpr int    DEFAULT_MAX_FREE_SECONDS  = 60;
    static constexpr size_t DEFAULT_MEMORY_BUDGET_BYTES = 48ULL * 1024ULL * 1024ULL;  // 48 MB
    // Back-compat alias for the default budget (was a hard constant).
    static constexpr size_t MEMORY_BUDGET_BYTES = DEFAULT_MEMORY_BUDGET_BYTES;

    /**
     * @brief Runtime capabilities a device tier configures before/between
     *        sessions (plan §3.2). Defaults reproduce the historical behaviour,
     *        so callers that never set them see no change. NoisyPad picks the
     *        tier (device RAM + Remote Config); the engine stays Android-agnostic.
     */
    struct LooperCapabilities {
        size_t memoryBudgetBytes = DEFAULT_MEMORY_BUDGET_BYTES;
        int    maxActiveTracks   = DEFAULT_MAX_ACTIVE_TRACKS;   // ceiling MAX_TRACKS_HW
        int    maxFreeSeconds    = DEFAULT_MAX_FREE_SECONDS;
        int    chunkPoolPrefill  = 0;   // chunks pre-allocated per track (0 = storage default)
    };

    // Push-based state-change notifications (progress/playing/peak/record) are
    // coalesced and emitted by wm::LooperStateEmitter (see mStateEmitter) —
    // thresholds live there.
    // Initial mix buffer capacity; grows on demand if Oboe gives larger callbacks.
    static constexpr int INITIAL_MIX_CAPACITY_FRAMES = 2048;

    AudioLooper() {
        mLooperMixBuf.resize(static_cast<size_t>(INITIAL_MIX_CAPACITY_FRAMES) * 2, 0.0f);
        mFxBusBuf.resize(static_cast<size_t>(INITIAL_MIX_CAPACITY_FRAMES) * 2, 0.0f);
    }
    ~AudioLooper() = default;

    /**
     * @brief Apply runtime capabilities. UI/control thread, before/between
     *        sessions. Safe-reduction rules (plan §3.2): lowering the budget with
     *        tracks already loaded never frees content — it only affects future
     *        allocations; lowering maxActiveTracks never deactivates a track that
     *        is already active (the limit is clamped up to the highest active
     *        track so the mix loop keeps covering it).
     */
    void setCapabilities(const LooperCapabilities& caps) {
        mMemoryBudgetBytes.store(caps.memoryBudgetBytes > 0 ? caps.memoryBudgetBytes
                                                            : DEFAULT_MEMORY_BUDGET_BYTES,
                                 std::memory_order_release);
        int reqTracks = std::clamp(caps.maxActiveTracks, 1, MAX_TRACKS_HW);
        reqTracks = std::max(reqTracks, highestActiveTrackPlusOne());
        mMaxActiveTracks.store(reqTracks, std::memory_order_release);
        mMaxFreeSeconds.store(std::max(1, caps.maxFreeSeconds), std::memory_order_release);
        mChunkPoolPrefill.store(std::max(0, caps.chunkPoolPrefill), std::memory_order_release);
    }

    LooperCapabilities getCapabilities() const {
        LooperCapabilities c;
        c.memoryBudgetBytes = mMemoryBudgetBytes.load(std::memory_order_acquire);
        c.maxActiveTracks   = mMaxActiveTracks.load(std::memory_order_acquire);
        c.maxFreeSeconds    = mMaxFreeSeconds.load(std::memory_order_acquire);
        c.chunkPoolPrefill  = mChunkPoolPrefill.load(std::memory_order_acquire);
        return c;
    }

    int getMaxActiveTracks() const { return mMaxActiveTracks.load(std::memory_order_acquire); }
    size_t getMemoryBudgetBytes() const { return mMemoryBudgetBytes.load(std::memory_order_acquire); }
    int getMaxFreeSeconds() const { return mMaxFreeSeconds.load(std::memory_order_acquire); }

    /**
     * @brief Update sample rate. Call from UI/control thread (NOT audio thread).
     *        Recomputes click envelope durations.
     */
    void setSampleRate(int sampleRate) {
        if (sampleRate <= 0) return;
        // Los clips de la cancion estan resampleados al rate viejo: un cambio los invalida y
        // apaga la agenda (el llamador, configureComponentsWithSampleRate, ya paro el callback).
        // El rate se publica bajo el mismo lock con que publishSongBus lo lee: un bus creado en
        // paralelo queda preparado al rate nuevo, o lo re-prepara este mismo metodo.
        std::lock_guard<std::mutex> busLock(mSongBusCtlMutex);
        if (sampleRate != mSampleRate.load(std::memory_order_acquire)) {
            mSong.invalidateForRate(sampleRate);
            // El bus «Espacio» (si existe) se re-prepara aca, con el RT quiesced como el resto.
            if (wm::ISongSpaceBus* bus = mSongBus.load(std::memory_order_acquire)) {
                bus->prepareSpaceBus(sampleRate, mSongBusMaxFrames.load(std::memory_order_relaxed));
            }
        }
        mSampleRate.store(sampleRate, std::memory_order_release);
        mClick.setSampleRate(sampleRate);
    }
    int getSampleRate() const { return mSampleRate.load(std::memory_order_acquire); }

    /**
     * @brief Pre-size the internal mix buffer to the largest audio block Oboe
     *        can deliver. Call from the UI/control thread on prepare()/stream
     *        (re)configuration, passing the max frames-per-callback (typically
     *        framesPerBurst × N). This eliminates the grow-on-demand resize()
     *        that would otherwise run on the audio thread the first time a
     *        callback exceeds INITIAL_MIX_CAPACITY_FRAMES (QW-4). Only grows;
     *        never shrinks. NOT RT-safe — never call from the audio thread.
     */
    void prepareMixBuffer(int maxBlockFrames) {
        if (maxBlockFrames <= 0) return;
        const size_t needed = static_cast<size_t>(maxBlockFrames) * 2;
        if (mLooperMixBuf.size() < needed) {
            mLooperMixBuf.resize(needed, 0.0f);
            LOOPER_LOGI("mix buffer pre-sized to %d frames (UI thread)", maxBlockFrames);
        }
        // REQ-007: el bus de efectos se dimensiona con el MISMO criterio y en el
        // mismo momento. Dejarlo fuera de acá lo condenaría a crecer en RT la
        // primera vez que alguien marque una pista.
        if (mFxBusBuf.size() < needed) {
            mFxBusBuf.resize(needed, 0.0f);
        }
        // REQ-055 S12: el bus de la cancion, solo si alguien lo creo (el movil no paga nada).
        std::lock_guard<std::mutex> busLock(mSongBusCtlMutex);
        if (maxBlockFrames > mMixPreparedFrames.load(std::memory_order_relaxed)) {
            mMixPreparedFrames.store(maxBlockFrames, std::memory_order_relaxed);   // lo lee publishSongBus
        }
        if (mSongBus.load(std::memory_order_acquire) != nullptr) sizeSongBusBuffers(maxBlockFrames);
    }

    // ========== Audio thread (RT-safe) ==========

    /**
     * @brief Audio thread tick. The optional `playFrame` parameter is the
     *        Transport's play position at the START of this audio block. It is
     *        used to fire armed recordings exactly at the requested trigger
     *        frame (downbeat-aligned).
     */
    /**
     * @brief Mezcla SÓLO las pistas marcadas para efectos, aguas arriba de la
     *        cadena (REQ-007). AUDIO THREAD.
     *
     * La llama `AudioEngine::applyEffectsAndLooper()` **antes** de
     * `mEffectChain.process()`, con el mismo `numFrames` que después le pasa a
     * `process()`. Entre las dos cubren el conjunto entero de pistas, y son
     * disjuntas por construcción: cada pista se mezcla exactamente una vez por
     * bloque, en un destino o en el otro.
     *
     * Acumula sobre `audioData` (no lo pisa), con el master del looper ya
     * aplicado — si no, una pista marcada ignoraría el fader general y el ruteo
     * cambiaría dos cosas en vez de una (AC-007.4).
     *
     * @return true si mezcló al menos una pista. El llamador lo usa para saltearse
     *         la suma cuando no hay ninguna marcada, que es el caso por defecto.
     */
    bool mixFxTracks(float* audioData, int numFrames) {
        if (!mEnabled.load(std::memory_order_acquire)) return false;
        if (numFrames <= 0) return false;

        const size_t needed = static_cast<size_t>(numFrames) * 2;
        if (mFxBusBuf.capacity() < needed) {
            // Mismo criterio que mLooperMixBuf: prepareMixBuffer() lo pre-dimensiona
            // desde el hilo de UI, y llegar acá es un alloc en RT que se CUENTA en
            // vez de loguearse (WD-1.1) — si dispara, dispara en todos los bloques.
            // RT-SAFE-ALLOW: fallback deliberado y documentado.
            mFxBusBuf.resize(needed);
            mFxBusGrownOnRt.bump();
        }
        std::memset(mFxBusBuf.data(), 0, sizeof(float) * needed);

        if (!mixTracksInto(mFxBusBuf.data(), numFrames, /*wantSendToFx=*/true)) {
            return false;   // ninguna pista marcada: ni ramp ni suma
        }

        float gainStart = 0.0f, gainEnd = 0.0f;
        masterRampFor(numFrames, gainStart, gainEnd);
        simd::applyStereoGainRamp(mFxBusBuf.data(), numFrames, gainStart, gainEnd);
        simd::addStereoBuffers(audioData, audioData, mFxBusBuf.data(), numFrames,
                               /*applyHeadroom=*/false);
        return true;
    }

    /**
     * @brief Abre el bloque de la cancion programada: adopta la agenda fresca y fija el frame del
     *        bloque (REQ-055 S11). AUDIO THREAD. El dueño del reloj lo llama UNA vez por bloque,
     *        con el play frame al inicio del bloque, ANTES de `mixFxTracks()` y de `process()`:
     *        las dos pasadas del bloque ven la misma fase. `process()` lo cierra. Sin esta
     *        llamada (playFrame < 0, o tests que llaman a `process()` solos) la cancion no suena
     *        y las pistas siguen por `TrackBuffer::mixInto`.
     */
    void beginBlock(int64_t playFrame, int numFrames) {
        mBlockOpen = playFrame >= 0;
        mSongBlockActive = mBlockOpen && mSong.beginSongBlock(playFrame, numFrames);
        // Inactiva -> activa: las voces arrancan en su mezcla, sin rampa desde una instancia fresca.
        if (mSongBlockActive && !mSongWasActive) mSong.snapVoicesToMix();
        mSongWasActive = mSongBlockActive;
    }

    /// `monitorGainStart/End` es el fader del volumen de monitoreo (REQ-065 D22): rampa de este
    /// bloque, aplicada al bus ENTRE el tap de grabacion y la suma de pistas. Una pista pre-camara
    /// (ya sumada a la entrada de la cadena) pasa por el fader; una post-cadena y la toma, no.
    /// En 1,0 / 1,0 —el default— no hay pasada extra.
    void process(float* audioData, int numFrames, int64_t playFrame = -1,
                 float monitorGainStart = 1.0f, float monitorGainEnd = 1.0f) {
        processImpl(audioData, numFrames, playFrame, monitorGainStart, monitorGainEnd);
        endLooperBlock();
    }

    void processImpl(float* audioData, int numFrames, int64_t playFrame,
                     float monitorGainStart = 1.0f, float monitorGainEnd = 1.0f) {
        const bool monitorFader = monitorGainStart != 1.0f || monitorGainEnd != 1.0f;
        if (!mEnabled.load(std::memory_order_acquire)) {
            // Sin looper no hay tap: el fader igual escala el bus.
            if (monitorFader) {
                simd::applyStereoGainRamp(audioData, numFrames, monitorGainStart, monitorGainEnd);
            }
            mClick.render(audioData, numFrames);
            return;
        }

        // ---- ARMED-RECORDING TRIGGER ----
        // If a track is armed and Transport's play position has reached or
        // passed the trigger frame, transition to recording. We do this first
        // so capture begins on this same audio block.
        int armed = mArmedTrack.load(std::memory_order_acquire);
        if (armed >= 0 && playFrame >= 0) {
            int64_t trigger = mArmedTriggerFrame.load(std::memory_order_acquire);
            if (playFrame + numFrames > trigger) {
                // The trigger falls inside (or before) this block — start now.
                // We accept up to one block of jitter (≤ ~10ms) for now.
                if (mSong.active()) {
                    // Carrera con songSetSchedule: el armado llego antes que la agenda y startRecording
                    // no graba bajo la cancion. Se descarta sin contarlo como disparado.
                    mArmedTrack.store(-1, std::memory_order_release);
                } else {
                    startRecording(armed);
                    mArmedTrack.store(-1, std::memory_order_release);
                    mArmedTriggered.fetch_add(1, std::memory_order_relaxed);
                }
            }
        }

        int recTrack = mRecordingTrack.load(std::memory_order_acquire);
        bool overdubbing = mOverdubbing.load(std::memory_order_acquire);

        // ---- CAPTURE (recording or overdub) ----
        // Skip the destructive writes (overdub, recording, tail) into recTrack
        // while an exporter is reading THAT track (ExportReadScope bit), to avoid
        // mid-snapshot mutation. Other tracks keep capturing (REQ-055 S4).
        // Playback is read-only and unaffected.
        //
        // Handshake with ExportReadScope (Dekker, all seq_cst): publish "writing
        // recTrack" BEFORE reading its reader count, clear it AFTER the last
        // write. The exporter bumps the count, then waits while this marks its
        // track. Either we see the count and skip, or it sees us and waits for
        // this block to end —
        // it can never copy a track this block is still writing. Two atomic
        // stores and one load per block: no lock, no alloc, no wait on this side.
        bool captureThisBlock = false;
        if (recTrack >= 0 && recTrack < MAX_TRACKS) {
            mCaptureWritingTrack.store(recTrack, std::memory_order_seq_cst);
            captureThisBlock =
                mExportReaders[recTrack].load(std::memory_order_seq_cst) == 0;
            if (!captureThisBlock) {
                // Skipped: stop marking at once, the exporter need not wait for us.
                mCaptureWritingTrack.store(-1, std::memory_order_seq_cst);
            }
        }
        if (captureThisBlock) {
            int trackLen = mTracks[recTrack].getLengthFrames();

            if (overdubbing && trackLen > 0) {
                // Use the target track's own playhead for overdub position.
                // QW-3: walk the block in contiguous runs up to each loop wrap
                // instead of a modulo per frame. pos stays in [0, trackLen); the
                // run length is bounded by whichever comes first — end of block or
                // the wrap — so a short loop under a large callback still works.
                int playHead = mTracks[recTrack].getPlayHead();
                float gain = mOverdubGain.load(std::memory_order_relaxed);
                float decay = mOverdubDecay.load(std::memory_order_relaxed);
                int pos = playHead % trackLen;   // one modulo total, not per frame
                if (pos < 0) pos += trackLen;
                int i = 0;
                while (i < numFrames) {
                    const int run = std::min(numFrames - i, trackLen - pos);
                    for (int k = 0; k < run; ++k) {
                        mTracks[recTrack].overdubFrame(
                            pos + k, audioData[(i + k) * 2], audioData[(i + k) * 2 + 1],
                            gain, decay);
                    }
                    i += run;
                    pos += run;
                    if (pos >= trackLen) pos = 0;
                }
            } else {
                // Normal recording with circular wrap-mix tail.
                // mRecordCapacityFrames = loopFrames + tailWindow (tailWindow is 0
                // for percussion / free-at-cap; set in startRecording).
                //   1. First `loopFrames` frames are captured linearly into the body.
                //   2. The next `tailWindow` frames — the audio still ringing past the
                //      loop boundary — are OVERDUBBED (mixed, soft-clipped) into the
                //      START of the loop with a decay, so sustained sounds bleed across
                //      the seam (standard looper behavior; mixed, not overwritten).
                // Checkpoints:
                //   1. Write head reaches loopCapacity -> finalize loop, start playback.
                //   2. remaining reaches 0 -> stop recording entirely.
                int capacity = mRecordCapacityFrames.load(std::memory_order_relaxed);
                int remaining = mRecordFramesRemaining.load(std::memory_order_relaxed);
                bool loopFinalized = mLoopFinalizedDuringRec.load(std::memory_order_relaxed);

                const int loopCap = mTracks[recTrack].getLoopCapacityFrames();
                const int tailWindow = capacity - loopCap;   // 0 = no wrap-mix
                const int recordedSoFar = capacity - remaining;
                const float invTail = (tailWindow > 0)
                    ? 1.0f / static_cast<float>(tailWindow) : 0.0f;

                int dropped = 0;
                for (int i = 0; i < numFrames && remaining > 0; ++i) {
                    const float l = audioData[i * 2];
                    const float r = audioData[i * 2 + 1];
                    const int pos = recordedSoFar + i;
                    if (pos < loopCap) {
                        // First pass — linear capture into the loop body.
                        if (!mTracks[recTrack].writeFrame(l, r)) ++dropped;
                    } else if (tailWindow > 0) {
                        // Wrap-mix tail — overdub the ringing continuation into the
                        // loop start with a quasi-exponential decay (1-t)^2.
                        const int tailIdx = pos - loopCap;       // 0..tailWindow-1
                        float fade = 1.0f - static_cast<float>(tailIdx) * invTail;
                        fade = fade * fade;
                        mTracks[recTrack].overdubFrame(tailIdx, l, r, fade, 0.0f);
                    }
                    remaining--;
                }
                mRecordFramesRemaining.store(remaining, std::memory_order_relaxed);
                if (dropped > 0) {
                    mFramesDropped.fetch_add(dropped, std::memory_order_relaxed);
                }

                // Update recording progress relative to the MUSICAL loop (0..1),
                // not total capacity. With a tail of 750ms appended after the loop,
                // total capacity exceeds the bar-aligned loop length by ~15-20% —
                // dividing by capacity drifts the progress bar off-beat. After the
                // loop boundary is crossed, progress sits at 1.0 while the tail
                // finishes capturing in the background, then recording stops.
                const int musicalLoop = mMusicalLoopFrames.load(std::memory_order_relaxed);
                if (musicalLoop > 0 && capacity > 0) {
                    const int written = capacity - remaining;
                    float recProg = static_cast<float>(written) / static_cast<float>(musicalLoop);
                    mRecordProgress.store(std::min(recProg, 1.0f), std::memory_order_relaxed);
                }

                // Checkpoint 1: loop boundary crossed → start playback.
                if (!loopFinalized && mTracks[recTrack].hasReachedLoopEnd()) {
                    finalizeLoopStartPlayback(recTrack);
                    mLoopFinalizedDuringRec.store(true, std::memory_order_release);
                }

                // Checkpoint 2: total buffer capacity reached → stop recording.
                // Applies in BOTH fixed and free-length modes: a free take can't
                // exceed its pre-sized buffer, so when the buffer fills we must
                // finalize and clear mRecordingTrack. Previously this was guarded
                // by !mFreeLength, which left isRecording() stuck true forever once
                // a free take hit the cap — the record button then stayed disabled.
                if (remaining <= 0) {
                    if (!mLoopFinalizedDuringRec.load(std::memory_order_relaxed)) {
                        // No tail captured (tail==0) — finalize loop now.
                        finalizeLoopStartPlayback(recTrack);
                    }
                    // Recording done (loop + tail).
                    mRecordingTrack.store(-1, std::memory_order_release);
                    mLoopFinalizedDuringRec.store(false, std::memory_order_release);
                }
            }
        }

        if (captureThisBlock) {
            // Last write of this block into recTrack is done: release the exporter.
            mCaptureWritingTrack.store(-1, std::memory_order_seq_cst);
        }

        // ---- FADER DE MONITOREO (REQ-065 D22) ----
        // Despues del tap (la toma no lleva el volumen de monitoreo) y antes de sumar las pistas
        // de `mixTracksInto` (las post-cadena no lo llevan).
        if (monitorFader) {
            simd::applyStereoGainRamp(audioData, numFrames, monitorGainStart, monitorGainEnd);
        }

        // ---- PLAYBACK (mix all tracks into temp buffer, apply master volume) ----
        // mLooperMixBuf grows on demand if Oboe delivers larger callbacks than the initial
        // capacity. The growth path runs on the audio thread, but is rare in steady state
        // (only first oversized callback triggers it). After grow, subsequent callbacks reuse.
        const size_t needed = static_cast<size_t>(numFrames) * 2;
        if (mLooperMixBuf.capacity() < needed) {
            // FALLBACK ONLY: prepareMixBuffer() should have pre-sized this from the
            // UI thread. Reaching here means a callback exceeded the pre-sized max
            // (or prepareMixBuffer was never called) — a real-time alloc we can't
            // avoid without dropping audio. Log at ERROR so it surfaces.
            // RT-SAFE-ALLOW: fallback deliberado y documentado. La alternativa
            // es descartar el bloque; se eligio alocar. Queda contado, no
            // logueado — WD-1.1: si esto dispara, dispara en TODOS los bloques
            // hasta que alguien reconfigure, y el LOOPER_LOGE que habia aca
            // convertia un problema de tamano en una tormenta de syscalls
            // encima de un thread que ya estaba en falta.
            mLooperMixBuf.resize(needed);
            mMixBufGrownOnRt.bump();
        }
        std::memset(mLooperMixBuf.data(), 0, sizeof(float) * needed);

        // Only iterate up to the active-track limit — saves CPU on low tiers, and
        // the limit is never below the highest active track (setCapabilities keeps
        // that invariant), so no active track is ever skipped.
        //
        // REQ-007: las pistas marcadas NO se mezclan acá — ya las mezcló
        // mixFxTracks(), aguas arriba de EffectChain. Es UN SOLO bucle que elige
        // conjunto, no dos bucles con condiciones complementarias, porque
        // `mixInto` avanza el playhead y los tres smoothers: mezclar una pista
        // dos veces por bloque no duplica su audio, le corre el tiempo al doble.
        mixTracksInto(mLooperMixBuf.data(), numFrames, /*wantSendToFx=*/false);
        // Con la cancion inactiva el bus sigue procesando con envio cero mientras haya cola.
        const bool songTaps = mSongBlockActive
                                  ? (finishSongMix(mLooperMixBuf.data(), numFrames), true)
                                  : runSongBusTail(mLooperMixBuf.data(), numFrames);

        // Apply master volume + accumulate into main output.
        // We replace the per-sample smoothing+accumulate scalar loop with two
        // SIMD passes: a linear gain ramp on the mix buffer followed by a
        // SIMD add into the main output. This matches the steady-state behavior
        // of the previous one-pole smoother to within ~0.1% (per-block linear
        // ramp instead of exponential smoothing) but is 2-4x faster on NEON.
        //
        // We compute gainStart from the previous block's smoother state and
        // gainEnd by simulating the smoother across `numFrames` samples,
        // preserving the smoother's continuity across audio blocks.
        //
        // REQ-007: el ramp lo calcula `masterRampFor`, que es PURO — no avanza el
        // smoother. Así `mixFxTracks()` puede pedir el MISMO ramp para este bloque
        // sin que el smoother corra dos veces, y el único que lo avanza es este
        // punto, igual que antes.
        float masterVolStart = 0.0f, masterVolEnd = 0.0f;
        masterRampFor(numFrames, masterVolStart, masterVolEnd);

        // Apply linear ramp to the mix buffer in-place (SIMD).
        simd::applyStereoGainRamp(mLooperMixBuf.data(), numFrames,
                                  masterVolStart, masterVolEnd);
        // Los taps (REQ-055 S12) se toman DESPUES del master del looper: cada uno recibe la misma
        // rampa, asi premezcla = suma de taps por construccion del grafo.
        if (songTaps) rampSongTaps(numFrames, masterVolStart, masterVolEnd);
        // Accumulate mix into output (SIMD). applyHeadroom=false → straight sum
        // (we don't want the default -6dB headroom; master vol already applied).
        simd::addStereoBuffers(audioData, audioData, mLooperMixBuf.data(), numFrames,
                               /*applyHeadroom=*/false);

        mMasterVolSmoother.store(masterVolEnd, std::memory_order_relaxed);

        mClick.render(audioData, numFrames);

        // ---- STATE-CHANGE NOTIFICATIONS (push-based) ----
        // Compare each track's observable state against the last-emitted
        // snapshot; push a LooperEvent when a threshold is crossed. Lock-free
        // and RT-safe — the dispatcher's queue absorbs jitter, a worker thread
        // drains it and invokes the Kotlin listener off the audio thread.
        if (mDispatcher) {
            mStateEmitter.emit(mTracks, mMaxActiveTracks.load(std::memory_order_relaxed),
                               mDispatcher,
                               mRecordingTrack.load(std::memory_order_acquire),
                               mRecordProgress.load(std::memory_order_relaxed));
        }
    }

    /**
     * @brief Register the dispatcher that the audio thread will push state
     *        events to. Set ONCE from the owning AudioEngine at construction
     *        time, before audio callbacks start. Pass nullptr to disable.
     *        Not thread-safe wrt audio thread — must be done before start.
     */
    void setEventDispatcher(wm::LooperEventDispatcher* dispatcher) {
        mDispatcher = dispatcher;
    }

    // ========== Control (UI thread) ==========

    /**
     * @brief Prepare a track sized to N musical bars at the current Transport
     *        BPM/beats-per-bar/sample rate. Convenience wrapper around prepareTrack.
     * @param trackIndex 0..MAX_TRACKS-1
     * @param bars Number of bars (>=1)
     * @param framesPerBar Frames-per-bar from Transport::framesPerBar(bars=1).
     *        Caller computes via Transport so we keep AudioLooper free of the
     *        Transport include and avoid header coupling.
     * @return true if allocated successfully
     */
    bool prepareTrackBars(int trackIndex, int bars, int framesPerBar, int sampleRate) {
        if (bars <= 0 || framesPerBar <= 0) return false;
        return prepareTrack(trackIndex, bars * framesPerBar, sampleRate);
    }

    bool prepareTrack(int trackIndex, int lengthFrames, int sampleRate) {
        // Reject tracks beyond the active-track limit (device tier), not just the
        // hardware ceiling — a low tier exposes fewer usable tracks.
        if (trackIndex < 0 || trackIndex >= mMaxActiveTracks.load(std::memory_order_acquire))
            return false;
        if (lengthFrames <= 0) return false;

        // Wrap-mix tail window (in frames): the ringing continuation past the loop
        // boundary is overdubbed INTO the loop start at record time, so no extra
        // buffer is allocated for it — the window is just metadata. tailMs is
        // global (see setTailMs); TrackBuffer caps it at loopFrames.
        const int tailMs = mTailMs.load(std::memory_order_acquire);
        const int tailFrames = (tailMs > 0)
            ? (tailMs * sampleRate) / 1000
            : 0;

        // Budget bounds RESERVED RAM (pool-owned chunks / dense buffer), not just
        // materialised pages — otherwise a paged track that pre-reserves its whole
        // capacity would read as ~0 and the cap could be blown many times over.
        size_t needed = static_cast<size_t>(lengthFrames) * 2 * sizeof(float);
        size_t currentUsage = getTotalReservedBytes();
        size_t trackCurrent = mTracks[trackIndex].reservedBytes();
        if (currentUsage - trackCurrent + needed
                > mMemoryBudgetBytes.load(std::memory_order_acquire)) {
            return false;
        }

        size_t allocated = mTracks[trackIndex].allocate(lengthFrames, sampleRate, tailFrames);
        return allocated > 0;
    }

    /**
     * @brief Set the tail capture length in milliseconds (default 250ms).
     *        Affects all tracks prepared AFTER this call (existing tracks unchanged).
     *        Set to 0 to disable tail capture (legacy behavior).
     *        Capped at 2000 ms.
     */
    void setTailMs(int ms) {
        if (ms < 0) ms = 0;
        if (ms > 2000) ms = 2000;
        mTailMs.store(ms, std::memory_order_release);
    }
    int getTailMs() const { return mTailMs.load(std::memory_order_acquire); }

    void startRecording(int trackIndex) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return;
        if (mSong.active()) return;   // la cancion programada ocupa las pistas (REQ-055 S11)
        const int loopCap = mTracks[trackIndex].getLoopCapacityFrames();
        if (loopCap <= 0) return;
        // Total frames to capture = loop body + wrap-mix tail window. The tail is
        // skipped for percussion tracks (hard seam, no bleed). The body is captured
        // linearly; the tail overdubs into the loop start (see process()).
        // Wrap-mix window never exceeds half the loop, so the baked decay can't
        // swamp the loop start on short loops.
        const int tailWindow = mTracks[trackIndex].isPercussionMode()
            ? 0 : std::min(mTracks[trackIndex].getTailFrames(), loopCap / 2);
        const int recordTotal = loopCap + tailWindow;
        mRecordCapacityFrames.store(recordTotal, std::memory_order_release);
        mRecordFramesRemaining.store(recordTotal, std::memory_order_release);
        // Musical loop length (excludes tail) — used by recording progress so the
        // bar fills in lockstep with the bar boundary, not the post-tail boundary.
        mMusicalLoopFrames.store(loopCap, std::memory_order_release);
        mRecordProgress.store(0.0f, std::memory_order_release);
        mLoopFinalizedDuringRec.store(false, std::memory_order_release);
        mOverdubbing.store(false, std::memory_order_release);
        mRecordingTrack.store(trackIndex, std::memory_order_release);
        mEnabled.store(true, std::memory_order_release);
    }

    /**
     * @brief Start recording with a pre-roll seed: writes `preRollFrames` of
     *        prior audio into the start of the track, then continues capturing
     *        live audio from the audio thread. Call from UI thread; the
     *        seed write is one-shot and finishes before recording begins.
     * @param trackIndex Target track.
     * @param preRollData Stereo interleaved buffer (size = preRollFrames * 2).
     * @param preRollFrames Number of pre-roll frames (clamped to track capacity-1).
     */
    void startRecordingWithPreRoll(int trackIndex, const float* preRollData, int preRollFrames) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return;
        if (mSong.active()) return;
        const int capacity = mTracks[trackIndex].getCapacityFrames();
        if (capacity <= 0) return;
        if (preRollFrames < 0) preRollFrames = 0;
        if (preRollFrames >= capacity) preRollFrames = capacity - 1;

        // Write the pre-roll into the buffer head BEFORE flipping the recording
        // flag so the audio thread doesn't race with our seed writes.
        if (preRollData && preRollFrames > 0) {
            for (int i = 0; i < preRollFrames; ++i) {
                mTracks[trackIndex].writeFrame(preRollData[i * 2], preRollData[i * 2 + 1]);
            }
        }

        // Now arm the audio thread to fill the remaining capacity.
        mRecordCapacityFrames.store(capacity, std::memory_order_release);
        mRecordFramesRemaining.store(capacity - preRollFrames, std::memory_order_release);
        mMusicalLoopFrames.store(mTracks[trackIndex].getLoopCapacityFrames(),
                                 std::memory_order_release);
        // Progress already accounts for the pre-roll seed.
        const float seedProgress = (capacity > 0)
            ? static_cast<float>(preRollFrames) / static_cast<float>(capacity)
            : 0.0f;
        mRecordProgress.store(seedProgress, std::memory_order_release);
        mLoopFinalizedDuringRec.store(false, std::memory_order_release);
        mOverdubbing.store(false, std::memory_order_release);
        mRecordingTrack.store(trackIndex, std::memory_order_release);
        mEnabled.store(true, std::memory_order_release);
    }

    /**
     * @brief Arm a track to start recording when the transport reaches
     *        `triggerFrame`. Used for downbeat-aligned multi-track sync.
     *        Caller computes triggerFrame via Transport::nextBarBoundary().
     *        Pass triggerFrame=0 to record immediately on next callback.
     */
    void armRecording(int trackIndex, int64_t triggerFrame) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return;
        if (mSong.active()) return;
        if (mTracks[trackIndex].getCapacityFrames() <= 0) return;
        mSyncRefTrack.store(-1, std::memory_order_release);  // plain arm = no phase-lock
        mSyncStartOffset.store(0, std::memory_order_release);
        mArmedTriggerFrame.store(triggerFrame, std::memory_order_release);
        mArmedTrack.store(trackIndex, std::memory_order_release);
        mEnabled.store(true, std::memory_order_release);
    }

    /**
     * @brief Arm `trackIndex` to begin recording when the loop reference (the
     *        longest active & playing track) next reaches its loop boundary, plus
     *        `latencyFrames` of round-trip compensation. Phase-locks an overdub
     *        layer to the existing loop:
     *          - the trigger lands `latencyFrames` after the reference's next
     *            loop-zero, so the user's downbeat (recorded late by the round
     *            trip) is captured at the new track's frame 0; and
     *          - at finalize the new track's playhead is set to the reference's
     *            playhead (see finalizeLoopStartPlayback) so the two loops play
     *            in phase.
     *        Assumes the reference plays at speed 1.0 and the new take's length is
     *        equal to (or a multiple of) the reference for a drift-free lock.
     * @param trackIndex   Track to record into (already prepared).
     * @param playFrameNow Transport play position at call time (passed by caller
     *                     so AudioLooper stays free of the Transport include).
     * @param latencyFrames Round-trip latency compensation in frames (>=0).
     * @param quantumFrames Optional start quantum WITHIN the reference cycle
     *                     (e.g. one bar in frames). 0 (default) = legacy behavior:
     *                     capture starts at the reference's next loop wrap. > 0:
     *                     capture starts at the next multiple of `quantumFrames`
     *                     inside the reference's cycle, so the user can punch in
     *                     without waiting a whole loop. The take's buffer then
     *                     starts mid-cycle (rotated content); the start offset is
     *                     remembered and cancelled at finalize (see
     *                     finalizeLoopStartPlayback) so playback still locks in
     *                     phase. `quantumFrames` should divide the reference
     *                     length (bars always do — loops are bar-exact).
     * @return the absolute trigger frame, or -1 if no reference track is playing
     *         (caller should fall back to a non-synced arm).
     */
    int64_t armSyncedToLoop(int trackIndex, int64_t playFrameNow, int latencyFrames,
                            int quantumFrames = 0) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return -1;
        if (mSong.active()) return -1;
        if (mTracks[trackIndex].getCapacityFrames() <= 0) return -1;
        if (latencyFrames < 0) latencyFrames = 0;

        int refIdx = -1;
        int refLen = 0;
        for (int i = 0; i < MAX_TRACKS; ++i) {
            if (i == trackIndex) continue;
            if (mTracks[i].isActive() && mTracks[i].isTrackPlaying()) {
                const int len = mTracks[i].getLoopLength();
                if (len > refLen) { refLen = len; refIdx = i; }
            }
        }
        if (refIdx < 0 || refLen <= 0) return -1;

        int playhead = mTracks[refIdx].getPlayHead();
        if (playhead < 0) playhead = 0;
        const int refPos = playhead % refLen;

        int framesToStart;
        int startOffset;
        if (quantumFrames > 0 && quantumFrames < refLen) {
            // Next quantum boundary (e.g. next bar) inside the reference cycle.
            framesToStart = quantumFrames - (refPos % quantumFrames);
            if (framesToStart <= 0) framesToStart = quantumFrames;
            startOffset = (refPos + framesToStart) % refLen;
        } else {
            // Legacy: next loop wrap → the take starts at the cycle's frame 0.
            framesToStart = refLen - refPos;
            if (framesToStart <= 0) framesToStart = refLen;
            startOffset = 0;
        }

        const int64_t trigger = playFrameNow
                              + static_cast<int64_t>(framesToStart)
                              + static_cast<int64_t>(latencyFrames);

        mSyncStartOffset.store(startOffset, std::memory_order_release);
        mSyncRefTrack.store(refIdx, std::memory_order_release);
        mArmedTriggerFrame.store(trigger, std::memory_order_release);
        mArmedTrack.store(trackIndex, std::memory_order_release);
        mEnabled.store(true, std::memory_order_release);
        return trigger;
    }

    /** Cancel any pending armed recording (does not affect a recording in progress). */
    void cancelArm() {
        mArmedTrack.store(-1, std::memory_order_release);
        mSyncRefTrack.store(-1, std::memory_order_release);
        mSyncStartOffset.store(0, std::memory_order_release);
    }

    int getArmedTrack() const {
        return mArmedTrack.load(std::memory_order_acquire);
    }

    /**
     * @brief Stop recording. In free-length mode, finalizes at current position.
     */
    void stopRecording() {
        int recTrack = mRecordingTrack.load(std::memory_order_acquire);
        if (recTrack >= 0 && recTrack < MAX_TRACKS) {
            if (!mOverdubbing.load(std::memory_order_acquire)) {
                finalizeCurrentRecording();
            } else {
                // Stop overdub
                mRecordingTrack.store(-1, std::memory_order_release);
                mOverdubbing.store(false, std::memory_order_release);
            }
        }
    }

    /**
     * @brief Abort the in-progress recording (if any) WITHOUT committing it.
     *
     * Unlike stopRecording() — which finalizes the take and starts playback —
     * abortRecording() throws away whatever has been captured so far and
     * leaves the target track in the idle/empty state. Used by scene-change
     * flows that would otherwise capture fade-out / FX-transition / fade-in
     * into the take.
     *
     * Safe to call when no recording is in progress (no-op).
     *
     * Lock-free / RT-safe: flips atomic flags then clears the track buffer.
     * Track::clear() resets play state and zeros the buffer (no allocation).
     */
    void abortRecording() {
        const int recTrack = mRecordingTrack.load(std::memory_order_acquire);
        const int armed = mArmedTrack.load(std::memory_order_acquire);

        // Always clear any armed-recording so a pending take doesn't fire
        // moments after the abort.
        mArmedTrack.store(-1, std::memory_order_release);
        mSyncRefTrack.store(-1, std::memory_order_release);
        mSyncStartOffset.store(0, std::memory_order_release);

        if (recTrack < 0 || recTrack >= MAX_TRACKS) {
            // Nothing was recording, but we may have cleared an armed slot.
            if (armed >= 0) {
                LOOPER_LOGI("abortRecording: cleared armed track %d", armed);
            }
            return;
        }

        // Stop the audio thread from writing further samples to the buffer.
        // The audio thread reads mRecordingTrack with acquire ordering, so
        // the next callback after this store will skip the capture branch.
        mRecordingTrack.store(-1, std::memory_order_release);
        mOverdubbing.store(false, std::memory_order_release);
        mLoopFinalizedDuringRec.store(false, std::memory_order_release);
        mRecordFramesRemaining.store(0, std::memory_order_release);
        mRecordProgress.store(0.0f, std::memory_order_release);

        // Discard any partial content. clear() zeros the buffer and resets
        // play state — the track returns to "empty / idle". Note: if this
        // was an overdub on an already-finalized track, clear() also wipes
        // the previously committed loop. That's the desired semantics for
        // a scene change: callers must decide before calling whether to
        // preserve overdub bases (current handleLoadScene path discards).
        mTracks[recTrack].clear();

        LOOPER_LOGI("abortRecording: discarded take on track %d", recTrack);
    }

    void startOverdub(int trackIndex) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return;
        if (mSong.active()) return;
        if (!mTracks[trackIndex].isActive()) return;
        mOverdubbing.store(true, std::memory_order_release);
        mRecordingTrack.store(trackIndex, std::memory_order_release);
    }

    /** Pause playback — keeps playhead positions, keeps tracks. */
    void pause() {
        for (int i = 0; i < MAX_TRACKS; ++i) {
            mTracks[i].setPlaying(false);
        }
    }

    /** Resume playback from current playhead positions. */
    void resume() {
        for (int i = 0; i < MAX_TRACKS; ++i) {
            if (mTracks[i].isActive()) {
                mTracks[i].setPlaying(true);
            }
        }
    }

    /** Stop everything — stops recording + pauses playback. Does NOT clear tracks. */
    void stopAll() {
        int recTrack = mRecordingTrack.load(std::memory_order_acquire);
        if (recTrack >= 0 && recTrack < MAX_TRACKS && !mOverdubbing.load(std::memory_order_acquire)) {
            finalizeCurrentRecording();
        }
        mRecordingTrack.store(-1, std::memory_order_release);
        mArmedTrack.store(-1, std::memory_order_release);
        mSyncRefTrack.store(-1, std::memory_order_release);
        mSyncStartOffset.store(0, std::memory_order_release);
        mOverdubbing.store(false, std::memory_order_release);
        for (int i = 0; i < MAX_TRACKS; ++i) {
            mTracks[i].setPlaying(false);
        }
    }

    void clearTrack(int trackIndex) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return;
        if (mRecordingTrack.load(std::memory_order_acquire) == trackIndex) {
            mRecordingTrack.store(-1, std::memory_order_release);
        }
        mTracks[trackIndex].clear();  // clear() resets mPlaying, mPlayHead, mProgress
    }

    /**
     * @brief Trim a track's buffer to its recorded length (frees unused capacity).
     *        UI/IO thread only — NOT RT-safe. No-op if recording into this track.
     *        Primarily used after a free-length take so the pre-sized 60s buffer
     *        is released back to the memory budget. Returns true if trimmed.
     */
    bool trimTrack(int trackIndex) {
        if (trackIndex < 0 || trackIndex >= MAX_TRACKS) return false;
        if (mRecordingTrack.load(std::memory_order_acquire) == trackIndex) return false;
        if (isTrackBeingRead(trackIndex)) return false;
        return mTracks[trackIndex].trimToLength();
    }

    void clearAll() {
        mRecordingTrack.store(-1, std::memory_order_release);
        mArmedTrack.store(-1, std::memory_order_release);
        mSyncRefTrack.store(-1, std::memory_order_release);
        mOverdubbing.store(false, std::memory_order_release);
        for (int i = 0; i < MAX_TRACKS; ++i) {
            mTracks[i].clear();  // clear() resets mPlaying, mPlayHead, mProgress
        }
        mRecordProgress.store(0.0f, std::memory_order_release);
    }

    // ========== Per-track playback control (lock-free) ==========

    void pauseTrack(int index) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setPlaying(false);
    }
    void resumeTrack(int index) {
        if (index >= 0 && index < MAX_TRACKS && mTracks[index].isActive()) {
            mTracks[index].setPlaying(true);
        }
    }
    bool isTrackPlaying(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return false;
        return mTracks[index].isTrackPlaying();
    }
    float getTrackProgress(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return 0.0f;
        return mTracks[index].getProgress();
    }
    int getTrackLengthFrames(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return 0;
        return mTracks[index].getLengthFrames();
    }
    void resetTrackPlayHead(int index) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].resetPlayHead();
    }
    /**
     * @brief Snapshot a track for undo, under the memory budget (REQ-045 D5).
     *
     * The budget bounds RESERVED RAM (same quantity prepareTrack and importTrack
     * bound), so the headroom this call may take is what the budget has left. Before
     * REQ-045 this always answered `true` and each call grew the chunk pool by the
     * whole take: K undos with no overdub between them reserved K times the content,
     * with nothing in the API saying so.
     */
    bool saveUndoSnapshot(int index) {
        if (index < 0 || index >= MAX_TRACKS) return false;
        const size_t budget = mMemoryBudgetBytes.load(std::memory_order_acquire);
        const size_t used   = getTotalReservedBytes();
        const size_t headroom = (budget > used) ? (budget - used) : 0;
        return mTracks[index].saveUndoSnapshot(headroom);
    }
    bool restoreUndo(int index) {
        if (index < 0 || index >= MAX_TRACKS) return false;
        return mTracks[index].restoreUndo();
    }
    bool hasUndo(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return false;
        return mTracks[index].hasUndo();
    }

    // ========== Export / Import (NOT RT-safe — call from IO thread) ==========
    //
    // Implementations live in LooperExporter.cpp (friend). The API surface here
    // is unchanged; only the bodies moved out of the header.

    // Backward-compat alias so existing callers keep using AudioLooper::ExportOptions.
    using ExportOptions = wm::ExportOptions;

    /**
     * @brief Export mix of all active tracks to a WAV file.
     *
     * While the tracks are rendered, an ExportReadScope makes the audio thread
     * skip destructive writes (record, overdub, finalize), so the buffer
     * contents read during export cannot be mutated mid-snapshot; the limiter,
     * resample and disk write run after it is released. Playback continues
     * normally during export. clear()/importTrack() callers are expected to also respect the
     * guard (enforced by JNI serialization on the UI/IO thread).
     *
     * @param filePath Output file path.
     * @param opts     Export options (bit depth, repeat, count-in, limiter, metadata).
     * @return true if successful.
     */
    bool exportMix(const char* filePath, const ExportOptions& opts);

    /** Backward-compat: defaults (16-bit, 1 loop, no count-in, limiter on). */
    bool exportMix(const char* filePath) {
        return exportMix(filePath, ExportOptions{});
    }

    /**
     * @brief Export each active track as a separate WAV file inside `directory`.
     *        Files are named "track_<idx>.wav" (idx is the original track index).
     *        All files share the same length (= longest track * repeatLoops) and
     *        bit depth, so they can be loaded into a DAW for external mixing.
     *
     * @param directory Output directory (must exist; trailing slash optional).
     * @param opts      Same options struct as exportMix. limiter is applied
     *                  PER STEM, not across the bus, so individual track peaks
     *                  are protected without inter-track gain interaction.
     * @return Number of stems written, or -1 on failure.
     */
    int exportStems(const char* directory, const ExportOptions& opts);

    /**
     * @brief Export a single track to a WAV file.
     * @param trackIndex Track to export (0-7)
     * @param filePath   Output file path
     * @param opts       Export options (defaults: 16-bit, no metadata, no limiter
     *                   to preserve original dynamics for DAW import).
     * @return true if successful
     */
    bool exportTrack(int trackIndex, const char* filePath, const ExportOptions& opts);

    /** Backward-compat overload. */
    bool exportTrack(int trackIndex, const char* filePath) {
        return exportTrack(trackIndex, filePath, ExportOptions{});
    }

    /**
     * @brief Session capture: write the FULL track buffer to a WAV.
     *
     * Unlike [exportTrack], this ignores any active loop region — the entire
     * recorded buffer is written so a session save/restore cycle is lossless
     * (the loop region is persisted as metadata by the caller and re-applied on
     * restore). Use [wav::BitDepth::FLOAT_32] for bit-exact round-trips.
     *
     * @param trackIndex Track to capture (0-7).
     * @param filePath   Output WAV path.
     * @param bitDepth   16/24-bit PCM or 32-bit float (float = lossless).
     * @return true if successful.
     */
    bool captureTrack(int trackIndex, const char* filePath, wav::BitDepth bitDepth);

    // ========== Export progress / cancel ==========

    /** [0..1] progress of last/in-flight export. Lock-free. */
    float getExportProgress() const {
        return mExportProgress.load(std::memory_order_acquire);
    }

    /** Set the cancel flag. exportMix/exportStems will bail at the next iteration. */
    void cancelExport() {
        mCancelExport.store(true, std::memory_order_release);
    }

    /**
     * Target sample rate for subsequent exports (0 = engine rate). When nonzero
     * and different from the engine rate, exportMix/exportStems resample the
     * rendered mix to this rate — e.g. 44100 for DAWs that default to 44.1 kHz.
     * WAV / stems path only; the caller keeps the engine rate for compressed export.
     */
    void setExportSampleRate(int sampleRate) {
        mExportSampleRate.store(sampleRate > 0 ? sampleRate : 0, std::memory_order_release);
    }

    bool isExportInProgress() const {
        return mExportInProgress.load(std::memory_order_acquire);
    }

    // ========== Cancion programada (REQ-055 S11) ==========
    //
    // Control (hilo de UI / IO), con el mutex propio de la cancion. `offline` = ningun hilo RT
    // concurrente (render offline): los clips retirados se liberan de inmediato.

    wm::SongStatus songLoadClip(const char* path, int sampleRate, int64_t regionStart,
                                int64_t regionEnd, int64_t loopFrames, bool offline,
                                int32_t& outId, bool rtStopped = false) {
        return mSong.loadClip(path, sampleRate, regionStart, regionEnd, loopFrames,
                              songContext(offline, rtStopped), outId);
    }

    wm::SongStatus songUnloadClip(int32_t id, bool offline, bool rtStopped = false) {
        return mSong.unloadClip(id, songContext(offline, rtStopped));
    }

    /**
     * @brief Publica la agenda (`count == 0` la apaga). Habilita el looper: el callback ya no
     *        retorna antes de mezclar. Mientras haya agenda las tomas no suenan y grabar/armar
     *        se rechaza; con grabacion armada o en curso, esto da InvalidOperation.
     */
    wm::SongStatus songSetSchedule(int64_t loopFrames, const wm::SongSection* sections,
                                   int32_t count, int64_t endFrame, bool offline,
                                   bool rtStopped = false) {
        const wm::SongStatus st = mSong.setSchedule(loopFrames, sections, count, endFrame,
                                                    songContext(offline, rtStopped));
        if (st == wm::SongStatus::Ok && count > 0) mEnabled.store(true, std::memory_order_release);
        return st;
    }

    int32_t songGetSection() const { return mSong.getSection(); }
    int64_t songGetLateAdoptions() const { return mSong.getLateAdoptions(); }

    /// Un render offline arranca de cero: sin colas de fundido ni smoothers del render anterior.
    void resetSongForRender() {
        mSong.resetVoicesForRender();
        mSongWasActive = false;
        mSongSpaceSeen = ~0u;   // el bus reaplica sus parametros en el primer bloque
        mSongBusLive = false;
        mSongBusStale = false;
        mSongBusQuietFrames = 0;
        mSongBusTailFrames = 0;
        mSongBusFadeLeft = -1;
        mSongBusRiseGain = 1.0f;
        mSongBusRiseInc = 0.0f;
        mSongBusRiseLeft = 0;
        if (wm::ISongSpaceBus* bus = mSongBus.load(std::memory_order_acquire)) bus->resetSpaceBus();
    }

    // ===== Mezcla propia de la cancion (REQ-055 S12, ADR-0013 §1) =====
    // Con la cancion activa la voz se gobierna SOLO por esto (+ la agenda): el volumen, paneo, mute
    // y sendToFx del TrackBuffer no la tocan, y ninguna voz entra a la cadena de escena.

    /// Control, cualquier hilo. Escalares independientes: el RT los lee una vez por bloque.
    void setSongMixTrack(int track, float gain, float pan, float send) {
        if (track < 0 || track >= MAX_TRACKS_HW) return;
        mSongMix[track].gain.store(gain, std::memory_order_relaxed);
        mSongMix[track].pan.store(pan, std::memory_order_relaxed);
        mSongMix[track].send.store(send, std::memory_order_relaxed);
    }

    /// La ganancia vigente de la mezcla de la cancion para `track` (sonda: 0 si no existe).
    float getSongMixTrackGain(int track) const {
        return track >= 0 && track < MAX_TRACKS_HW ? mSongMix[track].gain.load(std::memory_order_relaxed)
                                                   : 0.0f;
    }

    /// Control, cualquier hilo. El RT aplica el conjunto al bus cuando ve la version nueva.
    void setSongMixSpace(const wm::SongSpaceParams& p) {
        mSongSpace.reverbReturn.store(p.reverbReturn, std::memory_order_relaxed);
        mSongSpace.reverbSize.store(p.reverbSize, std::memory_order_relaxed);
        mSongSpace.reverbDecayS.store(p.reverbDecayS, std::memory_order_relaxed);
        mSongSpace.reverbDamping.store(p.reverbDamping, std::memory_order_relaxed);
        mSongSpace.reverbPreDelayMs.store(p.reverbPreDelayMs, std::memory_order_relaxed);
        mSongSpace.reverbLowCutHz.store(p.reverbLowCutHz, std::memory_order_relaxed);
        mSongSpace.reverbHighCutHz.store(p.reverbHighCutHz, std::memory_order_relaxed);
        mSongSpace.delayReturn.store(p.delayReturn, std::memory_order_relaxed);
        mSongSpace.delayTimeMs.store(p.delayTimeMs, std::memory_order_relaxed);
        mSongSpace.delayFeedback.store(p.delayFeedback, std::memory_order_relaxed);
        mSongSpaceVersion.fetch_add(1, std::memory_order_release);
    }

    /**
     * @brief Publica el bus «Espacio» (control). El looper NO es su dueño y el dueño no lo libera
     *        mientras el RT pueda correr. Lo prepara AL RATE ACTUAL bajo el lock que serializa con
     *        setSampleRate, y dimensiona las memorias del bloque ANTES de publicar el puntero, asi
     *        el RT que lo ve ya encuentra los buffers. La capacidad es al menos la que
     *        prepareMixBuffer ya le dio al looper: un bus creado despues de un prepareMixBuffer
     *        grande no queda mas chico que el bloque que el callback puede entregar.
     */
    void publishSongBus(wm::ISongSpaceBus* bus, int maxBlockFrames) {
        if (bus == nullptr || maxBlockFrames <= 0) return;
        std::lock_guard<std::mutex> busLock(mSongBusCtlMutex);
        const int frames = std::max(maxBlockFrames, mMixPreparedFrames.load(std::memory_order_relaxed));
        mSongBusMaxFrames.store(frames, std::memory_order_relaxed);
        bus->prepareSpaceBus(mSampleRate.load(std::memory_order_acquire), frames);
        sizeSongBusBuffers(frames);
        mSongBus.store(bus, std::memory_order_release);
    }
    bool hasSongBus() const { return mSongBus.load(std::memory_order_acquire) != nullptr; }
    int64_t getSongBusOverflowBlocks() const { return static_cast<int64_t>(mSongBusOverflow.get()); }
    /// Bloques cuyo envio traia una muestra no finita (se escribio 0) o de modulo > kSongSendLimit (se recorto).
    int64_t getSongBusGuardTrips() const { return static_cast<int64_t>(mSongBusGuard.get()); }
    /// Colas cortadas por el tope de la cola (600 s por defecto, con fundido).
    int64_t getSongBusTailCaps() const { return static_cast<int64_t>(mSongBusCaps.get()); }
    /// Sonda de test: el bus puede tener cola audible (lo lee el hilo que renderiza).
    bool isSongBusLive() const { return mSongBusLive; }
    /// Sonda de test, FUERA del RT y antes de renderizar: acorta el tope de la cola (default 600 s) para no simular 10 min.
    void setSongBusTailMaxSecondsForTest(double seconds) { mSongTailMaxSeconds = std::max(0.01, seconds); }

    /**
     * @brief Taps de una pasada offline (REQ-055 S12). `fx` y `tracks` (trackCount x frames x 2)
     *        llegan EN CERO y reciben, para el bloque que se va a renderizar, el retorno del bus y
     *        el seco post-fader/post-paneo de cada pista, ya con el master del looper. Solo el
     *        render offline (un hilo) los arma; el callback vivo no los toca.
     */
    void armSongTaps(float* fx, float* tracks, int trackCount, int frames) {
        mTapFx = fx;
        mTapTracks = tracks;
        mTapTrackCount = trackCount;
        mTapFrames = frames;
    }
    void disarmSongTaps() {
        mTapFx = nullptr;
        mTapTracks = nullptr;
        mTapTrackCount = 0;
        mTapFrames = 0;
    }

    wm::SongPlayer& song() { return mSong; }
    const wm::SongPlayer& song() const { return mSong; }

    // ========== Telemetry (lock-free counters) ==========
    //
    // Diagnostic metrics for runtime observability. All counters are monotonic
    // and use relaxed atomics — they're for human-facing dashboards, not
    // synchronization. Reset with resetTelemetry() (UI thread).

    /** Total frames the audio thread tried to record but couldn't (buffer full). */
    int64_t getFramesDropped() const {
        return mFramesDropped.load(std::memory_order_relaxed);
    }
    /** Total exports that finished writing successfully. */
    int64_t getExportsCompleted() const {
        return mExportsCompleted.load(std::memory_order_relaxed);
    }
    /** Total exports that failed (IO error, cancellation, no active tracks). */
    int64_t getExportsFailed() const {
        return mExportsFailed.load(std::memory_order_relaxed);
    }
    /** Total stem files written across all exportStems calls. */
    int64_t getStemsWritten() const {
        return mStemsWritten.load(std::memory_order_relaxed);
    }
    /** Total armed→fired recording transitions (downbeat sync). */
    int64_t getArmedTriggered() const {
        return mArmedTriggered.load(std::memory_order_relaxed);
    }

    void resetTelemetry() {
        mFramesDropped.store(0, std::memory_order_relaxed);
        mExportsCompleted.store(0, std::memory_order_relaxed);
        mExportsFailed.store(0, std::memory_order_relaxed);
        mStemsWritten.store(0, std::memory_order_relaxed);
        mArmedTriggered.store(0, std::memory_order_relaxed);
    }

    /**
     * @brief Import a WAV file into a track, replacing its content.
     *        The track must be stopped before importing.
     * @param trackIndex Track to load into (0-7)
     * @param filePath WAV file path
     * @param sampleRate Expected sample rate (for validation)
     * @return true if successful
     */
    bool importTrack(int trackIndex, const char* filePath, int sampleRate);

    /**
     * @brief importTrack with the CAUSE of the failure (REQ-045 D6).
     *
     * Same work, same result on success. Every failure the import can VALIDATE —
     * argument, format, IO, budget (source decode and reservation), and the decode's
     * own allocation — is decided before the destination track is touched, so it also
     * means "the previous take is still there, still audible, still unmuted". The one
     * exception is the allocator failing when the track reserves, after the decode held
     * the same RAM: that leaves the track empty and unmuted, reported as
     * `OutOfMemory` (AC-045.8). importTrack() is this, with the cause thrown away.
     */
    wm::ImportStatus importTrackChecked(int trackIndex, const char* filePath, int sampleRate);

    // ========== Track parameters (lock-free) ==========

    void setTrackMuted(int index, bool muted) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setMuted(muted);
    }
    void setTrackVolume(int index, float vol) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setVolume(vol);
    }
    void setTrackPan(int index, float pan) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setPan(pan);
    }
    void setTrackSpeed(int index, float speed) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setSpeed(speed);
    }
    /**
     * @brief Set how many times a track's loop plays before it auto-stops and
     *        emits TrackCompleted (F3.4). n <= 0 = infinite (default). RT-safe.
     */
    void setTrackPlayCount(int index, int plays) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setPlayCount(plays);
    }
    int getTrackRemainingPlays(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return -1;
        return mTracks[index].getRemainingPlays();
    }
    /** Switch a track's loop-seam profile (true = percussion / hard cut, no tail
     *  bleed; false = sustained / long crossfade + tail). Live & RT-safe. */
    void setTrackPercussionMode(int index, bool percussion) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setPercussionMode(percussion);
    }

    /**
     * @brief Rutear una pista POR la cadena de efectos (REQ-007). UI thread, RT-safe.
     *
     * Con `true` la pista se mezcla aguas ARRIBA de `EffectChain`, o sea entra al
     * bus del instrumento. Dos contrapartidas, documentadas y verificadas:
     * **recibe el fade** de pausa y cambio de escena (AC-007.5), y **entra al tap
     * de grabación** (AC-007.6) — grabar mientras suena la mete en la toma.
     *
     * Índice fuera de rango: sin efecto y sin crash, igual que el resto de la
     * familia `setTrack*`.
     */
    void setTrackSendToFx(int index, bool sendToFx) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].setSendToFx(sendToFx);
    }
    bool isTrackSendToFx(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return false;
        return mTracks[index].sendsToFx();
    }
    bool isTrackPercussionMode(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return false;
        return mTracks[index].isPercussionMode();
    }
    /**
     * @brief Get a waveform summary (peak amplitudes) for visualization.
     *
     * While the track is being captured (fresh recording or overdub, audio
     * thread mutating the buffer) we serve the LIVE incremental waveform (QW-6),
     * which is accumulated peak-per-bin as frames are written — race-free
     * (relaxed atomics) and with no O(n) buffer scan. When the track is idle we
     * compute fresh bins by scanning the buffer directly for full accuracy.
     *
     * @param index Track index
     * @param outBins Output array (caller-allocated, size = numBins)
     * @param numBins Number of bins to generate (1..MAX_WAVEFORM_BINS_CACHE)
     * @return Number of bins written
     */
    int getTrackWaveform(int index, float* outBins, int numBins) {
        if (index < 0 || index >= MAX_TRACKS || !outBins || numBins <= 0) return 0;
        if (!mTracks[index].isActive()) return 0;

        // Decide whether it's safe to read the live buffer.
        // It's NOT safe if: track is being overdubbed, OR track is the active
        // recording target (writeFrame may extend the buffer mid-read).
        const int recTrack = mRecordingTrack.load(std::memory_order_acquire);
        const bool busyWriting = (recTrack == index);
        // REQ-055 S4: while this track is the write target, ALWAYS serve the live
        // waveform. The old "fresh scan if an export is reading it" relied on the
        // read guard outliving the scan; the guard now covers only the copy, so
        // the audio thread can resume writing mid-scan.
        if (busyWriting) {
            // QW-6: serve the live incremental waveform instead of a stale cache.
            // It's built from peak-per-bin as frames are captured (writeFrame /
            // overdubFrame), so it tracks the take in real time with no O(n) scan
            // and no race (relaxed atomics, writer stores / reader loads).
            return mTracks[index].getLiveWaveform(outBins, numBins);
        }

        // Fresh compute (idle track, UI thread). Read via sampleAt so this works
        // for both the dense and the paged storage backends.
        const TrackBuffer& track = mTracks[index];
        int length = track.getLengthFrames();
        if (length <= 0) return 0;

        const int actualBins = std::min(numBins, MAX_WAVEFORM_BINS_CACHE);
        int framesPerBin = length / actualBins;
        if (framesPerBin <= 0) framesPerBin = 1;

        for (int bin = 0; bin < actualBins; ++bin) {
            float peak = 0.0f;
            int start = bin * framesPerBin;
            int end = std::min(start + framesPerBin, length);
            for (int f = start; f < end; ++f) {
                float absL = std::abs(track.sampleAt(f, 0));
                float absR = std::abs(track.sampleAt(f, 1));
                float m = std::max(absL, absR);
                if (m > peak) peak = m;
            }
            outBins[bin] = peak;
        }
        // Pad caller buffer with zeros if numBins > MAX_WAVEFORM_BINS_CACHE.
        for (int bin = actualBins; bin < numBins; ++bin) outBins[bin] = 0.0f;
        return actualBins;
    }

    float getTrackSpeed(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return 1.0f;
        return mTracks[index].getSpeed();
    }
    void setOverdubGain(float g) { mOverdubGain.store(g, std::memory_order_release); }
    void setOverdubDecay(float d) { mOverdubDecay.store(d, std::memory_order_release); }
    void setEnabled(bool e) { mEnabled.store(e, std::memory_order_release); }
    void setFreeLength(bool f) { mFreeLength.store(f, std::memory_order_release); }

    // ========== Master volume (lock-free) ==========

    void setMasterVolume(float vol) {
        mMasterVolume.store(std::clamp(vol, 0.0f, 1.5f), std::memory_order_release);
    }
    float getMasterVolume() const {
        return mMasterVolume.load(std::memory_order_acquire);
    }

    // ========== Loop Region (lock-free delegates) ==========

    // Frames are int64_t at the public/JNI contract (plan §3.5) so the ABI never
    // has to widen when high-tier devices record multi-hour tracks. TrackBuffer
    // still stores frames as int32 today, so saturate into range before delegating
    // (a valid loop region is always well under INT_MAX frames ≈ 12.4 h @48k).
    void setTrackLoopRegion(int index, int64_t start, int64_t end) {
        if (index < 0 || index >= MAX_TRACKS) return;
        const int s = static_cast<int>(std::clamp<int64_t>(start, INT32_MIN, INT32_MAX));
        const int e = static_cast<int>(std::clamp<int64_t>(end, INT32_MIN, INT32_MAX));
        mTracks[index].setLoopRegion(s, e);
    }
    void resetTrackLoopRegion(int index) {
        if (index >= 0 && index < MAX_TRACKS) mTracks[index].resetLoopRegion();
    }

    /**
     * @brief Onset bounds (first/last audible frame) of a track, for trimming the
     *        leading/trailing silence of a free take. UI/IO thread only.
     *
     * This used to return the pair packed into an int64, which left NO channel for
     * failure: 0 meant both "invalid index" and a result. It also dropped
     * TrackBuffer's bool, so a silent track came back as (0, length) — identical to
     * a track that is audible end to end. The packing belongs to the JNI layer,
     * which cannot return two ints; nothing else needs it.
     *
     * @param outFirst,outLast Written ONLY when this returns true. TrackBuffer
     *        writes into them before its own early returns, so they are filled from
     *        locals here rather than passed straight through — a caller that reads
     *        them after a false must see what it had.
     * @return false if the index is invalid or the track has no audible content.
     *         `outLast` is exclusive, and a true result always has
     *         outLast > outFirst (so the pair is never (0, 0) on success).
     */
    bool findTrackContentBounds(int index, float thresholdRatio,
                                int& outFirst, int& outLast) const {
        if (index < 0 || index >= MAX_TRACKS) return false;
        int first = 0, last = 0;
        if (!mTracks[index].findContentBounds(thresholdRatio, first, last)) return false;
        outFirst = first;
        outLast = last;
        return true;
    }
    /**
     * @brief Detect onsets in a track for tempo derivation (free auto-loop).
     *        UI/IO thread only. @return number of onsets written.
     */
    int detectTrackOnsets(int index, int* outOnsets, int maxOnsets,
                          int hopFrames, float sensitivity) const {
        if (index < 0 || index >= MAX_TRACKS) return 0;
        return mTracks[index].detectOnsets(outOnsets, maxOnsets, hopFrames, sensitivity);
    }

    /**
     * @brief La serie de PITCH de una pista, offline, en frames del buffer (REQ-043 S1,
     *        WV-3.2). UI/IO thread only; nunca desde el callback.
     *
     * Recorre la region `[loopStart, loopEnd)` con el preset de voz del motor (40 ms,
     * 60–1200 Hz, `TrackAnalysis.h`) y un hop EXACTO de `hopFrames`. Cada punto lleva
     * `frame` = centro de su ventana, absoluto en frames del buffer (el mismo eje que
     * `detectTrackOnsets`); el primero cae en `loopStart + W/2` y el ultimo en
     * `≤ loopEnd − W/2`. `freqHz = 0 ∧ confidence = 0` exactos donde no hay pitch, nunca
     * interpolado.
     *
     * CUANDO SE PUEDE LEER: la misma disciplina que `getTrackWaveform` y `detectOnsets`.
     * Una pista inactiva, o la que el thread de audio esta grabando (`writeFrame`
     * extiende el buffer a mitad de lectura), devuelve **0 elementos** — que es el
     * contrato de MINI-030 / R-API-59: "0 = no hay", no "0 = vacio".
     *
     * @param outFrames,outHz,outConf  arrays paralelos de `maxPoints` (caller-allocated).
     *        Cota superior para dimensionarlos: `loopLength / hopFrames + 1`.
     * @return puntos escritos, nunca negativo.
     */
    int analyzeTrackPitch(int index, int hopFrames, int* outFrames, float* outHz,
                          float* outConf, int maxPoints) const {
        if (index < 0 || index >= MAX_TRACKS || hopFrames <= 0 || maxPoints <= 0) return 0;
        if (!outFrames || !outHz || !outConf) return 0;
        // UNA guarda para todo el camino, aca y no en cada assign (auditoria de #342): la copia
        // mono, el buffer decimado del detector y el ring del probe asignan, y esto lo llama
        // una `wma_*` que es `extern "C"`: un bad_alloc que cruce esa frontera es
        // std::terminate en el proceso del consumidor. "No pude" es 0 elementos, como
        // detectOnsets.
        try {
            std::vector<float> mono;
            int regionStart = 0;
            if (!copyTrackRegionMono(index, mono, regionStart)) return 0;
            const int sr = mSampleRate.load(std::memory_order_acquire);
            return wma::track_analysis::pitchSeriesOverMono(
                mono.data(), static_cast<int>(mono.size()), sr, regionStart, hopFrames,
                wma::track_analysis::voiceWindowFrames(sr), outFrames, outHz, outConf,
                maxPoints);
        } catch (...) {
            return 0;
        }
    }

    /**
     * @brief La ENVOLVENTE RMS de una pista, cruda y lineal [0, 1], decimada a un bin
     *        por `hopFrames` sobre la region (REQ-043 S1, WV-3.1). UI/IO thread only.
     *
     * Ventana = hop, sin solapar; `*outFirstFrame = loopStart`; `bins = floor(loopLength
     * / hopFrames)` — la cola menor que un hop no tiene bin. Sin normalizar y sin dB: el
     * consumidor normaliza al pico. Misma regla de lectura y de "0 elementos" que
     * `analyzeTrackPitch`.
     *
     * @param outBins  `maxBins` floats (caller-allocated). Cota: `loopLength / hopFrames`.
     * @param outFirstFrame  escrito SOLO cuando devuelve > 0.
     * @return bins escritos, nunca negativo.
     */
    int getTrackLevelEnvelope(int index, int hopFrames, float* outBins, int maxBins,
                              int* outFirstFrame) const {
        if (index < 0 || index >= MAX_TRACKS || hopFrames <= 0 || maxBins <= 0) return 0;
        if (!outBins || !outFirstFrame) return 0;
        try {   // misma guarda y misma razon que analyzeTrackPitch
            std::vector<float> mono;
            int regionStart = 0;
            if (!copyTrackRegionMono(index, mono, regionStart)) return 0;
            const int bins = wma::track_analysis::levelEnvelopeOverMono(
                mono.data(), static_cast<int>(mono.size()), hopFrames, outBins, maxBins);
            if (bins > 0) *outFirstFrame = regionStart;
            return bins;
        } catch (...) {
            return 0;
        }
    }

    /**
     * @brief Bar-snap + seam-bake a free take's loop region (Free-loop auto-sync,
     *        phases A+C). Pads with silence if loopEnd runs past the recording,
     *        bakes the seam wrap-mix when tailFrames>0, and sets the loop region.
     *        UI/IO thread only; no-op while recording into or exporting this track.
     * @return true on success.
     */
    bool finalizeFreeLoop(int index, int loopStart, int loopEnd, int tailFrames) {
        if (index < 0 || index >= MAX_TRACKS) return false;
        if (mRecordingTrack.load(std::memory_order_acquire) == index) return false;
        if (isTrackBeingRead(index)) return false;
        return mTracks[index].finalizeFreeLoop(loopStart, loopEnd, tailFrames);
    }

    int getTrackLoopStart(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return 0;
        return mTracks[index].getLoopStart();
    }
    int getTrackLoopEnd(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return 0;
        return mTracks[index].getLoopEnd();
    }

    /** Trigger a metronome click. RT-safe — can be called from UI or audio thread. */
    void triggerClick(bool isDownbeat) {
        mClick.trigger(isDownbeat);
    }

    /**
     * @brief Push a Beat event (REQ-017). RT-safe: solo `pushFromRT()` sobre la
     *        cola lock-free. Llamado por `Transport::tick()` desde la MISMA
     *        iteracion del bucle que dispara el click.
     *
     * 🔴 Es una llamada APARTE de `triggerClick()` a proposito, y no es estilo.
     * `triggerClick` esta declarado invocable desde el thread de UI y tiene un
     * llamador que no viene de la grilla: `wma_looper_trigger_click`. Plegarle la
     * emision adentro haria emitir un beat FANTASMA en ese camino — sin indice
     * valido y sin ancla.
     *
     * @param beatIndex     Indice del beat que acaba de sonar, monotono desde que
     *                      se armo el metronomo.
     * @param nextBeatFrame Frame ABSOLUTO del PROXIMO beat, en la escala de
     *                      `Transport::getPlayFrame()`.
     *
     * ⚠️ El ancla viaja en un `int32_t`, asi que es exacta hasta 2^31 frames de
     * transport corrido sin `resetPlayPosition()`: **12,4 h a 48 kHz y 6,2 h a
     * 96 kHz**. El bound esta aceptado explicitamente (REQ-017); pasarlo requiere
     * ensanchar la ABI del callback, no un parche aca.
     */
    void emitBeat(int beatIndex, int64_t nextBeatFrame) {
        if (mDispatcher == nullptr) return;
        mDispatcher->pushFromRT(wm::LooperEvent{
            wm::LooperEvent::Type::Beat,
            static_cast<int32_t>(nextBeatFrame),
            static_cast<float>(beatIndex)});
    }

    // ========== State queries (lock-free) ==========

    /**
     * @brief Index of the active track with the LONGEST LOOP, or -1 if none.
     *
     * 🔴 The unit here is the loop REGION, not the buffer. The engine plays
     * `[loopStart, loopEnd)` and normalises progress against it
     * (`TrackBuffer::process`), so a "master" measured in buffer frames describes
     * something that never plays: a free take is trimmed to its first onset and an
     * imported sample is bar-snapped short of its buffer end.
     *
     * 🔑 It exists so that [getProgress] and [getMasterLoopFrames] can never
     * disagree. They used to pick the track separately AND in different units —
     * progress region-relative, master in buffer frames — so every consumer that
     * multiplied one by the other got a wrong duration, off by `buffer / region`.
     * Sharing the selection makes the pair correct by construction rather than by
     * coincidence.
     */
    int longestLoopTrack() const {
        int longestIdx = -1;
        int longestLen = 0;
        for (int i = 0; i < MAX_TRACKS; ++i) {
            if (!mTracks[i].isActive()) continue;
            const int len = mTracks[i].getLoopLength();
            if (len > longestLen) { longestLen = len; longestIdx = i; }
        }
        return longestIdx;
    }

    /** Progress (0..1) of the active track with the longest loop. */
    float getProgress() const {
        const int idx = longestLoopTrack();
        return (idx >= 0) ? mTracks[idx].getProgress() : 0.0f;
    }
    float getRecordProgress() const { return mRecordProgress.load(std::memory_order_acquire); }
    /** True if any track is currently playing. */
    bool isPlaying() const {
        for (int i = 0; i < MAX_TRACKS; ++i) {
            if (mTracks[i].isTrackPlaying()) return true;
        }
        return false;
    }
    bool isRecording() const { return mRecordingTrack.load(std::memory_order_acquire) >= 0; }
    int getRecordingTrack() const { return mRecordingTrack.load(std::memory_order_acquire); }
    /**
     * @brief The master loop: the LONGEST LOOP among active tracks, in frames.
     *
     * That is `loopEnd - loopStart` of the track [longestLoopTrack] picks — the
     * span that actually repeats — and NOT the longest buffer. Paired with
     * [getProgress], which is normalised against that same region, so
     * `progress * getMasterLoopFrames()` is a real frame offset into the loop.
     */
    int getMasterLoopFrames() const {
        const int idx = longestLoopTrack();
        return (idx >= 0) ? mTracks[idx].getLoopLength() : 0;
    }

    bool isTrackActive(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return false;
        return mTracks[index].isActive();
    }
    float getTrackPeakLevel(int index) const {
        if (index < 0 || index >= MAX_TRACKS) return 0.0f;
        return mTracks[index].getPeakLevel();
    }
    const TrackBuffer& getTrack(int index) const { return mTracks[index]; }

private:
    /**
     * @brief Activate the loop for playback while recording continues into the
     *        tail region. Called when the write head crosses the loop boundary.
     */
    void finalizeLoopStartPlayback(int recTrack) {
        if (recTrack < 0 || recTrack >= MAX_TRACKS) return;
        mTracks[recTrack].finalizeRecording();

        // Phase-lock a sync-armed overdub (armSyncedToLoop) to its reference: set
        // the new track's playhead to the reference's current playhead instead of
        // resetting to 0. Because capture started `latencyFrames` after the
        // reference's loop-zero, the reference is now `latencyFrames` into its
        // loop, so the new track's frame 0 (the user's downbeat) will play exactly
        // when the reference next wraps to 0 — the two loops lock in phase and the
        // round-trip latency is cancelled. -1 (the solo/first-take case) keeps the
        // legacy resetPlayHead(), so that path is unchanged.
        //
        // Quantized start (armSyncedToLoop with quantumFrames > 0): the take's
        // frame 0 corresponds to cycle position `mSyncStartOffset`, not 0 — so
        // the lock position is the reference playhead SHIFTED BACK by that
        // offset (mod refLen). With offset 0 this reduces to the legacy formula.
        // The result is < refLen <= take length, so it's always a valid position.
        const int syncRef = mSyncRefTrack.load(std::memory_order_acquire);
        if (syncRef >= 0 && syncRef < MAX_TRACKS && syncRef != recTrack
            && mTracks[syncRef].isActive()) {
            const int startOffset = mSyncStartOffset.load(std::memory_order_acquire);
            const int refLen = mTracks[syncRef].getLoopLength();
            float pos = mTracks[syncRef].getPlayHeadF();
            if (startOffset > 0 && refLen > 0) {
                pos -= static_cast<float>(startOffset);
                while (pos < 0.0f) pos += static_cast<float>(refLen);
            }
            mTracks[recTrack].setPlayHeadF(pos);
        } else {
            mTracks[recTrack].resetPlayHead();
        }
        mSyncRefTrack.store(-1, std::memory_order_release);
        mSyncStartOffset.store(0, std::memory_order_release);
        mTracks[recTrack].setPlaying(true);

        // Also start any other active tracks that should be playing.
        for (int i = 0; i < MAX_TRACKS; ++i) {
            if (mTracks[i].isActive() && !mTracks[i].isTrackPlaying()) {
                mTracks[i].setPlaying(true);
            }
        }
    }

    /**
     * @brief Finalize a recording in progress — used by stopRecording() and
     *        free-length mode. Stops capture immediately and starts playback.
     *        Tail region (if any) may be partially captured at this point.
     */
    void finalizeCurrentRecording() {
        int recTrack = mRecordingTrack.load(std::memory_order_acquire);
        if (recTrack < 0 || recTrack >= MAX_TRACKS) return;

        if (!mLoopFinalizedDuringRec.load(std::memory_order_acquire)) {
            finalizeLoopStartPlayback(recTrack);
        }
        mRecordingTrack.store(-1, std::memory_order_release);
        mLoopFinalizedDuringRec.store(false, std::memory_order_release);
    }

    bool hasAnyActiveTracks() const {
        for (int i = 0; i < MAX_TRACKS; ++i) {
            if (mTracks[i].isActive()) return true;
        }
        return false;
    }

    // ========== Export internals ==========

    // The offline exporter reads track buffers + the export-guard atomics below.
    friend class wm::LooperExporter;
    // Host tests hold an ExportReadScope directly to pin the RT side of the
    // per-track guard deterministically (REQ-055 S4). Defined only in tests.
    friend struct AudioLooperTestAccess;

    /**
     * @brief RAII marker of an export OPERATION, end to end (copy, render, disk
     *        write): drives isExportInProgress() and resets cancel/progress. It
     *        does NOT block the audio thread — that is ExportReadScope, which is
     *        held only while track buffers are actually read (REQ-055 S4).
     */
    class ExportGuard {
    public:
        explicit ExportGuard(AudioLooper& l) : mLooper(l) {
            mLooper.mExportInProgress.store(true, std::memory_order_release);
            mLooper.mCancelExport.store(false, std::memory_order_release);
            mLooper.mExportProgress.store(0.0f, std::memory_order_release);
        }
        ~ExportGuard() {
            mLooper.mExportInProgress.store(false, std::memory_order_release);
        }
        ExportGuard(const ExportGuard&) = delete;
        ExportGuard& operator=(const ExportGuard&) = delete;
    private:
        AudioLooper& mLooper;
    };

    /**
     * @brief RAII scope during which an exporter READS the buffers of the tracks
     *        in `mask`. The audio thread skips destructive writes (record,
     *        overdub, wrap-mix tail) while it is held, so the copy sees an
     *        immutable snapshot. Hold it for the copy/render only, never for disk
     *        IO: every block it covers is capture the audio thread throws away.
     *        IO thread only.
     */
    class ExportReadScope {
    public:
        static constexpr uint32_t allTracks() {
            return (MAX_TRACKS_HW >= 32) ? ~0u : ((1u << MAX_TRACKS_HW) - 1u);
        }
        static constexpr uint32_t track(int index) { return 1u << index; }

        /** Returns only once the audio thread cannot write any track in `mask`. */
        ExportReadScope(AudioLooper& l, uint32_t mask) : mLooper(l), mMask(mask) {
            for (int t = 0; t < MAX_TRACKS_HW; ++t) {
                if (mMask & (1u << t)) {
                    mLooper.mExportReaders[t].fetch_add(1, std::memory_order_seq_cst);
                }
            }
            mLooper.waitForCaptureBlockOutside(mMask);
        }
        ~ExportReadScope() { release(); }
        /** End the read early (idempotent): the rest of the export is RAM/disk only. */
        void release() {
            if (mMask == 0) return;
            for (int t = 0; t < MAX_TRACKS_HW; ++t) {
                if (mMask & (1u << t)) {
                    mLooper.mExportReaders[t].fetch_sub(1, std::memory_order_release);
                }
            }
            mMask = 0;
        }
        ExportReadScope(const ExportReadScope&) = delete;
        ExportReadScope& operator=(const ExportReadScope&) = delete;
    private:
        AudioLooper& mLooper;
        uint32_t mMask;
    };

    /** True while an exporter holds an ExportReadScope over `index`. */
    bool isTrackBeingRead(int index) const {
        return mExportReaders[index].load(std::memory_order_acquire) != 0;
    }

    /**
     * @brief IO thread, other half of the process() handshake: after the bits of
     *        `mask` are published, wait while the audio thread is inside a capture
     *        block into one of those tracks. That block read the mask BEFORE our
     *        bit landed (otherwise it would not be marking), so it may be writing;
     *        every later block sees the bit and skips. Bounded by one audio block.
     *        With the audio stopped the mark is -1 and this returns at once.
     *        The same yield loop as TrackBuffer::waitForRenderIdle().
     */
    void waitForCaptureBlockOutside(uint32_t mask) const {
        while (true) {
            const int w = mCaptureWritingTrack.load(std::memory_order_seq_cst);
            if (w < 0 || (mask & (1u << w)) == 0) return;
            std::this_thread::yield();
        }
    }

    void updateExportProgress(float p) {
        if (p < 0.0f) p = 0.0f;
        if (p > 1.0f) p = 1.0f;
        mExportProgress.store(p, std::memory_order_release);
    }

    // Upper bound on bins produced by the O(n) fresh-compute path in
    /**
     * @brief Copia la region `[loopStart, loopEnd)` de una pista a mono `(L+R)/2`, la
     *        misma convencion que el ring del afinador (REQ-043 S1).
     *
     * Es el UNICO lugar que decide si es seguro leer para el analisis offline: pista
     * activa y que NO sea la que el thread de audio esta grabando. Un overdub tambien
     * escribe la pista que graba, y esa es la misma pista, asi que el chequeo del
     * `mRecordingTrack` cubre los dos casos. La lectura va por `sampleAt`, que sirve
     * para los dos backends de almacenamiento.
     *
     * 🔴 TOCTOU HEREDADO DE `getTrackWaveform`, declarado: la guarda lee `mRecordingTrack`
     * una vez y despues copia sin lock. Si entre medio se dispara el trigger de una pista
     * ARMADA sobre este indice, o entra el ultimo bloque de un overdub, la copia sale
     * RASGADA (una serie con un tramo viejo y otro nuevo), no un crash: `sampleAt` nunca
     * lee fuera del almacenamiento reservado. Es el mismo contrato que el waveform y los
     * onsets aceptan; el consumidor re-analiza cuando la toma termina.
     *
     * Asigna (`mono.assign`) SIN guarda propia: la unica guarda de excepciones vive en
     * `analyzeTrackPitch` / `getTrackLevelEnvelope`, que envuelven todo el camino.
     *
     * @return false si no hay nada que leer (inactiva, grabando o region vacia); entonces
     *         `mono` queda vacio.
     */
    bool copyTrackRegionMono(int index, std::vector<float>& mono, int& outRegionStart) const {
        mono.clear();
        const TrackBuffer& track = mTracks[index];
        if (!track.isActive()) return false;
        if (mRecordingTrack.load(std::memory_order_acquire) == index) return false;
        const int length = track.getLengthFrames();
        const int start = std::clamp(track.getLoopStart(), 0, std::max(0, length));
        const int end = std::clamp(track.getLoopEnd(), start, std::max(0, length));
        const int region = end - start;
        if (region <= 0) return false;
        mono.assign(static_cast<size_t>(region), 0.0f);
        for (int f = 0; f < region; ++f) {
            mono[static_cast<size_t>(f)] =
                0.5f * (track.sampleAt(start + f, 0) + track.sampleAt(start + f, 1));
        }
        outRegionStart = start;
        return true;
    }

    // getTrackWaveform (used when the track is idle/finished). The live path
    // (QW-6) has its own resolution in TrackBuffer::kLiveWaveformBins.
    static constexpr int MAX_WAVEFORM_BINS_CACHE = 512;

    size_t getTotalAllocatedBytes() const {
        size_t total = 0;
        for (int i = 0; i < MAX_TRACKS_HW; ++i) {
            total += mTracks[i].allocatedBytes();
        }
        return total;
    }

    // Real RAM reserved across all tracks (pool-owned chunks / dense buffers). This
    // is what the memory budget bounds — allocatedBytes() only counts pages that
    // already hold audio, which under-counts the chunk pool's full-capacity
    // pre-reservation until a take is trimmed to its recorded length.
    size_t getTotalReservedBytes() const {
        return getTracksReservedBytes() + mSong.reservedBytes();
    }

    // Lo reservado por las tomas solas; los clips de la cancion los cuenta el SongPlayer.
    size_t getTracksReservedBytes() const {
        size_t total = 0;
        for (int i = 0; i < MAX_TRACKS_HW; ++i) total += mTracks[i].reservedBytes();
        return total;
    }

    // Highest active track index + 1 (0 if none). Used to clamp maxActiveTracks
    // reductions so a lowered limit never stops mixing an already-active track.
    int highestActiveTrackPlusOne() const {
        for (int i = MAX_TRACKS_HW - 1; i >= 0; --i) {
            if (mTracks[i].isActive()) return i + 1;
        }
        return 0;
    }

    TrackBuffer mTracks[MAX_TRACKS_HW];

    // Cancion programada. beginBlock()/endLooperBlock() y mSongBlockActive son del audio thread.
    wm::SongPlayer mSong;
    static_assert(wm::kSongMaxTracks == MAX_TRACKS_HW,
                  "las voces de la cancion cubren las mismas pistas que el looper");
    bool mBlockOpen{false};
    bool mSongBlockActive{false};
    bool mSongWasActive{false};

    // Mezcla propia de la cancion (REQ-055 S12). Todo escalar, atomico e independiente.
    struct SongTrackMix {
        std::atomic<float> gain{1.0f};
        std::atomic<float> pan{0.0f};
        std::atomic<float> send{0.0f};
    };
    SongTrackMix mSongMix[MAX_TRACKS_HW];
    struct SongSpaceAtomics {
        std::atomic<float> reverbReturn{0.0f};
        std::atomic<float> reverbSize{0.8f};
        std::atomic<float> reverbDecayS{2.0f};
        std::atomic<float> reverbDamping{0.5f};
        std::atomic<float> reverbPreDelayMs{20.0f};
        std::atomic<float> reverbLowCutHz{80.0f};
        std::atomic<float> reverbHighCutHz{12000.0f};
        std::atomic<float> delayReturn{0.0f};
        std::atomic<float> delayTimeMs{250.0f};
        std::atomic<float> delayFeedback{0.35f};
    };
    SongSpaceAtomics mSongSpace;
    std::atomic<uint32_t> mSongSpaceVersion{0};
    uint32_t mSongSpaceSeen{0};                  // audio thread
    std::atomic<wm::ISongSpaceBus*> mSongBus{nullptr};
    std::atomic<int> mSongBusMaxFrames{4096};
    std::atomic<int> mMixPreparedFrames{0};      // el bloque mas grande que prepareMixBuffer dimensiono
    std::mutex mSongBusCtlMutex;                 // control: dimensionar / re-preparar el bus
    bool mSongBusRun{false};                     // audio thread: el bus corre en ESTE bloque
    // Cola del bus tras desactivarse la cancion (D-S12-18). Todo del audio thread.
    bool mSongBusLive{false};                    // el bus puede tener cola audible
    bool mSongBusStale{false};                   // un bloque no entro al bus con cola audible: reiniciar al reactivar
    int64_t mSongBusQuietFrames{0};              // frames seguidos con el bus bajo el umbral
    int64_t mSongBusTailFrames{0};               // frames de cola desde que la cancion dejo de alimentar el bus
    int64_t mSongBusFadeLeft{-1};                // frames que le quedan al fundido del tope; -1 = no hay fundido
    double mSongTailMaxSeconds{kSongTailDefaultMaxSeconds};   // tope de la cola; solo la sonda de test lo cambia, fuera del RT
    int64_t mSongBusRiseLeft{0};                 // frames que le quedan a la subida; 0 = no sube
    float mSongBusRiseGain{1.0f};                // ganancia del retorno mientras sube tras reactivar a mitad del fundido
    float mSongBusRiseInc{0.0f};                 // incremento por frame de esa subida
    std::vector<float> mSongSendBuf;
    std::vector<float> mSongFxBuf;
    std::vector<float> mSongScratch;
    wma::RtCounter mSongBusOverflow;
    wma::RtCounter mSongBusGuard;
    wma::RtCounter mSongBusCaps;
    static constexpr float kSongTailSilence = 1e-6f;          // -120 dBFS
    static constexpr double kSongTailQuietSeconds = 2.5;      // > el delay maximo (2 s)
    // Tope de la cola (defensa en profundidad: con los rangos de la C API el bus se apaga solo) y
    // duracion FIJA del fundido que la cierra, repartida en los bloques que hagan falta.
    static constexpr double kSongTailDefaultMaxSeconds = 600.0;
    static constexpr double kSongTailFadeSeconds = 0.05;
    static constexpr float kSongSendLimit = 64.0f;            // tope del envio al bus: 16 pistas x ganancia 2 x clip ~1, con margen
    // Taps de la pasada offline (un solo hilo): ver armSongTaps().
    float* mTapFx{nullptr};
    float* mTapTracks{nullptr};
    int mTapTrackCount{0};
    int mTapFrames{0};

    wm::SongContext songContext(bool offline, bool rtStopped = false) const {
        wm::SongContext ctx;
        ctx.sampleRate = mSampleRate.load(std::memory_order_acquire);
        ctx.maxActiveTracks = mMaxActiveTracks.load(std::memory_order_acquire);
        ctx.budgetBytes = mMemoryBudgetBytes.load(std::memory_order_acquire);
        ctx.usedBytes = getTracksReservedBytes();
        ctx.recordingBusy = mRecordingTrack.load(std::memory_order_acquire) >= 0 ||
                            mArmedTrack.load(std::memory_order_acquire) >= 0;
        ctx.immediate = offline;
        ctx.rtStopped = rtStopped;
        return ctx;
    }

    // Runtime capabilities (plan §3.2). setCapabilities()/getters are UI thread;
    // mMaxActiveTracks is read from the audio thread each block (atomic).
    std::atomic<size_t> mMemoryBudgetBytes{DEFAULT_MEMORY_BUDGET_BYTES};
    std::atomic<int>    mMaxActiveTracks{DEFAULT_MAX_ACTIVE_TRACKS};
    std::atomic<int>    mMaxFreeSeconds{DEFAULT_MAX_FREE_SECONDS};
    std::atomic<int>    mChunkPoolPrefill{0};

    // Event dispatcher (non-owning). Set once via setEventDispatcher() from
    // the owning AudioEngine before audio callbacks start. Read from the
    // audio thread; never written from RT.
    wm::LooperEventDispatcher* mDispatcher{nullptr};

    // Coalesces + emits push state events (progress/playing/peak/record).
    // Holds the "last emitted" bookkeeping; audio thread only.
    wm::LooperStateEmitter mStateEmitter;
    static_assert(wm::LooperStateEmitter::kMaxTracks >= MAX_TRACKS,
                  "LooperStateEmitter must cover all looper tracks");

    std::atomic<int> mRecordingTrack{-1};
    std::atomic<int> mArmedTrack{-1};
    std::atomic<int64_t> mArmedTriggerFrame{0};
    // Reference track for a sync-armed overdub layer (armSyncedToLoop). When >=0,
    // the just-finalized take is phase-locked to this track's playhead instead of
    // resetting to 0, compensating round-trip latency so the overdub aligns.
    // -1 = no sync (solo/first take) — finalize keeps its legacy resetPlayHead().
    std::atomic<int> mSyncRefTrack{-1};
    // Cycle position (frames within the reference loop) at which a quantized
    // sync-armed take starts capturing (armSyncedToLoop quantumFrames > 0).
    // 0 = capture starts at the cycle's frame 0 (legacy wrap-armed path).
    // Cancelled out at finalize so the rotated take still phase-locks.
    std::atomic<int> mSyncStartOffset{0};
    std::atomic<bool> mOverdubbing{false};
    std::atomic<bool> mLoopFinalizedDuringRec{false};
    // Default wrap-mix tail window. 500ms gives sustained sounds room to ring
    // across the seam without baking a large chunk of new playing into the loop
    // start. (The old 1750ms was tuned for the removed playback-fade tail.)
    std::atomic<int> mTailMs{500};   // Wrap-mix decay window (ms)
                                    // 750ms covers most natural decays (pads, reverb tails,
                                    // long pianos). NoisyPad can override via setTailMs().

    // Export progress + cancellation. mExportInProgress is the public "an export
    // is running" flag (ExportGuard); it does not gate the audio thread.
    mutable std::atomic<bool>  mExportInProgress{false};
    // mExportReaders[t] = ExportReadScopes currently reading track t's buffer.
    // This, not mExportInProgress, is what the audio thread consults before
    // writing. A COUNT, not a bit: two overlapping exports (stems + a take
    // capture on another thread) must not let the first to finish re-enable
    // writes the other is still reading.
    std::atomic<uint16_t>      mExportReaders[MAX_TRACKS_HW] = {};
    // Track the audio thread is writing in the current block (-1 = none). Set
    // before it reads mExportReaders, cleared after its last write; the other
    // half of the ExportReadScope handshake.
    std::atomic<int>           mCaptureWritingTrack{-1};
    static_assert(MAX_TRACKS_HW <= 32, "ExportReadScope masks hold one bit per track");
    mutable std::atomic<bool>  mCancelExport{false};
    mutable std::atomic<float> mExportProgress{0.0f};
    // Target export rate (0 = engine rate). Set from the UI before an export.
    std::atomic<int>           mExportSampleRate{0};

    // Telemetry counters (relaxed atomics; observability only, not synchronization).
    mutable std::atomic<int64_t> mFramesDropped{0};
    mutable std::atomic<int64_t> mExportsCompleted{0};
    mutable std::atomic<int64_t> mExportsFailed{0};
    mutable std::atomic<int64_t> mStemsWritten{0};
    mutable std::atomic<int64_t> mArmedTriggered{0};
    std::atomic<int> mRecordFramesRemaining{0};
    std::atomic<int> mRecordCapacityFrames{0};
    std::atomic<int> mMusicalLoopFrames{0};  // Bar-aligned loop length (excludes tail)
    std::atomic<bool> mEnabled{false};
    std::atomic<bool> mFreeLength{false};
    std::atomic<float> mRecordProgress{0.0f};
    std::atomic<float> mOverdubGain{0.8f};
    std::atomic<float> mOverdubDecay{0.0f};

    // Master volume (applied to combined looper output)
    std::atomic<float> mMasterVolume{1.0f};
    std::atomic<float> mMasterVolSmoother{1.0f};

    // Pre-allocated mixing buffer (heap, grows on demand from audio thread).
    // Sized at construction to INITIAL_MIX_CAPACITY_FRAMES, only grows if a callback
    // ever exceeds it (one-shot allocation, then steady-state).
    /**
     * @brief Mezcla el subconjunto de pistas cuyo flag de envío a efectos coincide
     *        con `wantSendToFx`. AUDIO THREAD. @return true si mezcló alguna.
     *
     * Es UNA función y no dos bucles: la invariante "cada pista se mezcla una vez
     * por bloque" queda garantizada porque los dos llamadores piden conjuntos
     * complementarios del mismo recorrido, no porque dos condiciones escritas por
     * separado resulten complementarias.
     *
     * El flag se lee UNA vez por pista y por bloque, acá: un cambio a mitad de
     * bloque se aplica en el siguiente, que es lo que evita el clic (AC-007.3).
     */
    bool mixTracksInto(float* dst, int numFrames, bool wantSendToFx) {
        const int maxActive = mMaxActiveTracks.load(std::memory_order_relaxed);
        if (mSongBlockActive) {
            // Con la cancion activa NINGUNA voz entra a la cadena de escena: todas suenan en la
            // pasada no-FX, con la mezcla propia de la cancion.
            if (wantSendToFx) return false;
            mixSongVoices(dst, numFrames, maxActive);
            return true;
        }
        bool any = false;
        for (int t = 0; t < maxActive; ++t) {
            if (mTracks[t].sendsToFx() != wantSendToFx) continue;
            mTracks[t].mixInto(dst, numFrames);
            any = true;
        }
        return any;
    }

    /// Las voces de la cancion: seco post-fader/post-paneo en `dry`; el envio, en mSongSendBuf.
    void mixSongVoices(float* dry, int numFrames, int maxActive) {
        const size_t needed = static_cast<size_t>(numFrames) * 2;
        wm::ISongSpaceBus* bus = mSongBus.load(std::memory_order_acquire);
        mSongBusRun = bus != nullptr && songBusFits(*bus, numFrames);
        if (bus != nullptr && !mSongBusRun) mSongBusOverflow.bump();   // bloque mas grande que el bus
        if (mSongBusRun) std::memset(mSongSendBuf.data(), 0, sizeof(float) * needed);

        for (int t = 0; t < maxActive; ++t) {
            const float gain = mSongMix[t].gain.load(std::memory_order_relaxed);
            const float pan = mSongMix[t].pan.load(std::memory_order_relaxed);
            const float send = mSongMix[t].send.load(std::memory_order_relaxed);
            float* tap = (mTapTracks != nullptr && t < mTapTrackCount && numFrames <= mTapFrames)
                             ? mTapTracks + static_cast<size_t>(t) * static_cast<size_t>(mTapFrames) * 2
                             : nullptr;
            const bool toBus = mSongBusRun && (send > 0.0f || mSong.voiceSendActive(t));
            float* dest = dry;
            if (tap != nullptr) {
                dest = tap;
            } else if (toBus) {
                dest = mSongScratch.data();
                std::memset(dest, 0, sizeof(float) * needed);
            }
            float sendStart = 0.0f, sendEnd = 0.0f;
            mSong.renderSongVoice(t, dest, numFrames, gain, pan, send, sendStart, sendEnd);
            if (dest != dry) simd::addStereoBuffers(dry, dry, dest, numFrames, /*applyHeadroom=*/false);
            if (toBus) {
                const float inc = (sendEnd - sendStart) / static_cast<float>(numFrames);
                float* sendBuf = mSongSendBuf.data();
                for (int i = 0; i < numFrames; ++i) {
                    const float g = sendStart + inc * static_cast<float>(i);
                    sendBuf[i * 2] += dest[i * 2] * g;
                    sendBuf[i * 2 + 1] += dest[i * 2 + 1] * g;
                }
            }
        }
    }

    /// Corre el bus «Espacio» sobre el envio y suma su retorno a la premezcla (antes del master).
    void finishSongMix(float* dry, int numFrames) {
        if (!mSongBusRun) return;
        wm::ISongSpaceBus* bus = mSongBus.load(std::memory_order_acquire);
        if (bus == nullptr) return;
        if (mSongBusStale) {
            // Un bloque salto el bus, o el tope de la cola lo corto: su estado no es confiable, no suena al reactivar.
            bus->resetSpaceBus();
            mSongSpaceSeen = ~0u;
            mSongBusStale = false;
        }
        if (mSongBusFadeLeft > 0) {
            // Reactivada a mitad del fundido: el retorno sube desde donde iba, sin escalon.
            startSongBusRise(static_cast<float>(mSongBusFadeLeft) / static_cast<float>(songTailFadeFrames()));
        }
        mSongBusLive = true;
        mSongBusQuietFrames = 0;
        mSongBusTailFrames = 0;
        mSongBusFadeLeft = -1;
        const uint32_t version = mSongSpaceVersion.load(std::memory_order_acquire);
        if (version != mSongSpaceSeen) {
            mSongSpaceSeen = version;
            bus->applySpaceParams(loadSongSpace());
        }
        sanitizeSongSend(numFrames);
        bus->runSpaceBus(mSongSendBuf.data(), mSongFxBuf.data(), numFrames);
        riseSongBusReturn(numFrames);
        simd::addStereoBuffers(dry, dry, mSongFxBuf.data(), numFrames, /*applyHeadroom=*/false);
        if (mTapFx != nullptr && numFrames <= mTapFrames) {
            std::memcpy(mTapFx, mSongFxBuf.data(), sizeof(float) * static_cast<size_t>(numFrames) * 2);
        }
    }

    int64_t songTailFadeFrames() const {
        const double rate = static_cast<double>(mSampleRate.load(std::memory_order_acquire));
        return std::max<int64_t>(1, static_cast<int64_t>(rate * kSongTailFadeSeconds));
    }

    void startSongBusRise(float fromGain) {
        mSongBusRiseLeft = songTailFadeFrames();
        mSongBusRiseGain = fromGain;
        mSongBusRiseInc = (1.0f - fromGain) / static_cast<float>(mSongBusRiseLeft);
    }

    /// Aplica a mSongFxBuf la subida del retorno (si la hay) y la avanza. Dura los mismos frames
    /// que el fundido, cuente el bloque que cuente. AUDIO THREAD.
    void riseSongBusReturn(int numFrames) {
        if (mSongBusRiseLeft <= 0) return;
        const int ramp = static_cast<int>(std::min<int64_t>(numFrames, mSongBusRiseLeft));
        const float start = mSongBusRiseGain;
        mSongBusRiseLeft -= ramp;
        const float end = mSongBusRiseLeft == 0 ? 1.0f : std::min(1.0f, start + mSongBusRiseInc * static_cast<float>(ramp));
        simd::applyStereoGainRamp(mSongFxBuf.data(), ramp, start, end);
        mSongBusRiseGain = end;
    }

    /**
     * @brief Saneo del envio (AUDIO THREAD): una muestra no finita (un clip con NaN/Inf) se escribe
     *        como 0 y una de modulo > kSongSendLimit (64) se recorta a ese limite; en ambos casos el
     *        bloque se cuenta (`getSongBusGuardTrips`). Un clip float WAV con 3e38 es finito pero la
     *        reverb suma L+R y desborda a Inf, y sus lineas quedarian envenenadas. 64 = 16 pistas x
     *        ganancia 2 x clip ~1 con margen para float > 1: ningun envio legitimo lo alcanza. No es
     *        una guarda por pico de la SALIDA (el delay a 0,9 llega a ~50x el envio y eso es normal).
     *        `!(|v| <= max)` es verdadero tambien para NaN.
     */
    void sanitizeSongSend(int numFrames) {
        float* send = mSongSendBuf.data();
        const size_t n = static_cast<size_t>(numFrames) * 2;
        bool bad = false;
        for (size_t i = 0; i < n; ++i) {
            const float v = send[i];
            if (!(std::abs(v) <= kSongSendLimit)) {
                send[i] = std::abs(v) <= std::numeric_limits<float>::max() ? std::copysign(kSongSendLimit, v) : 0.0f;
                bad = true;
            }
        }
        if (bad) mSongBusGuard.bump();
    }

    /// Los tres buffers del bloque y la capacidad PROPIA del bus alcanzan para `numFrames`.
    bool songBusFits(const wm::ISongSpaceBus& bus, int numFrames) const {
        const size_t needed = static_cast<size_t>(numFrames) * 2;
        return mSongSendBuf.size() >= needed && mSongFxBuf.size() >= needed &&
               mSongScratch.size() >= needed && numFrames <= bus.spaceBusCapacityFrames();
    }

    /**
     * @brief Bloque SIN cancion: el bus procesa con envio cero y su cola suena natural hasta que
     *        TODO lo que hay dentro de el quede bajo -120 dBFS durante mas que el delay maximo
     *        (2 s). El silencio se mide ANTES de los retornos (la salida 100 % wet de la reverb y
     *        del delay), asi un retorno en 0 no apaga un bus cuyas lineas siguen llenas. Con los
     *        rangos de la C API (realimentacion <= 0,9, damping <= 0,95) la linea del delay es
     *        estable con cualquier fraccion y la cola se agota sola. Un corte de seguridad, solo
     *        para un bus fuera de control: el tope de la cola (600 s), que cierra con un FUNDIDO
     *        de kSongTailFadeSeconds (50 ms) repartido en los bloques que hagan falta, y marca el
     *        bus viejo: lo reinicia la proxima activacion (memset en el RT, falla ya contada).
     *        Sin alloc. Devuelve si el FX de este bloque entro a la mezcla (los taps lo toman).
     *        AUDIO THREAD.
     */
    bool runSongBusTail(float* dry, int numFrames) {
        if (!mSongBusLive) return false;
        wm::ISongSpaceBus* bus = mSongBus.load(std::memory_order_acquire);
        if (bus == nullptr) return false;
        if (!songBusFits(*bus, numFrames)) {
            mSongBusOverflow.bump();
            mSongBusLive = false;
            mSongBusStale = true;
            return false;
        }
        const size_t n = static_cast<size_t>(numFrames) * 2;
        std::memset(mSongSendBuf.data(), 0, sizeof(float) * n);
        const uint32_t version = mSongSpaceVersion.load(std::memory_order_acquire);
        if (version != mSongSpaceSeen) {
            mSongSpaceSeen = version;
            bus->applySpaceParams(loadSongSpace());
        }
        bus->runSpaceBus(mSongSendBuf.data(), mSongFxBuf.data(), numFrames);
        riseSongBusReturn(numFrames);
        const int64_t rate = mSampleRate.load(std::memory_order_acquire);
        if (mSongBusFadeLeft < 0) {
            mSongBusTailFrames += numFrames;
            if (static_cast<double>(mSongBusTailFrames) >= static_cast<double>(rate) * mSongTailMaxSeconds) {
                mSongBusFadeLeft = std::max<int64_t>(1, static_cast<int64_t>(static_cast<double>(rate) * kSongTailFadeSeconds));
            }
        }
        const bool fading = mSongBusFadeLeft >= 0;
        if (fading) {
            const int64_t total = std::max<int64_t>(1, static_cast<int64_t>(static_cast<double>(rate) * kSongTailFadeSeconds));
            const int64_t left = mSongBusFadeLeft;
            const int ramp = static_cast<int>(std::min<int64_t>(numFrames, left));
            simd::applyStereoGainRamp(mSongFxBuf.data(), ramp, static_cast<float>(left) / static_cast<float>(total),
                                      static_cast<float>(left - ramp) / static_cast<float>(total));
            std::memset(mSongFxBuf.data() + static_cast<size_t>(ramp) * 2, 0,
                        sizeof(float) * static_cast<size_t>(numFrames - ramp) * 2);
            mSongBusFadeLeft = left - ramp;
            if (mSongBusFadeLeft == 0) {
                mSongBusCaps.bump();
                mSongBusLive = false;
                mSongBusStale = true;
            }
        }
        simd::addStereoBuffers(dry, dry, mSongFxBuf.data(), numFrames, /*applyHeadroom=*/false);
        if (mTapFx != nullptr && numFrames <= mTapFrames) {
            std::memcpy(mTapFx, mSongFxBuf.data(), sizeof(float) * n);
        }
        if (fading) return true;
        // Lo que el bus tiene adentro (antes de los retornos) y lo que de verdad sale: un retorno
        // <= 1 deja el segundo por debajo del primero, pero un bus de prueba solo reporta la salida.
        float peak = bus->spaceBusPreReturnPeak();
        for (size_t i = 0; i < n; ++i) peak = std::max(peak, std::abs(mSongFxBuf[i]));
        mSongBusQuietFrames = peak < kSongTailSilence ? mSongBusQuietFrames + numFrames : 0;
        if (static_cast<double>(mSongBusQuietFrames) >= static_cast<double>(rate) * kSongTailQuietSeconds) {
            mSongBusLive = false;   // todo < -120 dBFS: no hace falta vaciar nada
        }
        return true;
    }

    void rampSongTaps(int numFrames, float gainStart, float gainEnd) {
        if (numFrames > mTapFrames) return;
        if (mTapFx != nullptr) simd::applyStereoGainRamp(mTapFx, numFrames, gainStart, gainEnd);
        if (mTapTracks == nullptr) return;
        for (int t = 0; t < mTapTrackCount; ++t) {
            simd::applyStereoGainRamp(
                mTapTracks + static_cast<size_t>(t) * static_cast<size_t>(mTapFrames) * 2, numFrames,
                gainStart, gainEnd);
        }
    }

    wm::SongSpaceParams loadSongSpace() const {
        wm::SongSpaceParams p;
        p.reverbReturn = mSongSpace.reverbReturn.load(std::memory_order_relaxed);
        p.reverbSize = mSongSpace.reverbSize.load(std::memory_order_relaxed);
        p.reverbDecayS = mSongSpace.reverbDecayS.load(std::memory_order_relaxed);
        p.reverbDamping = mSongSpace.reverbDamping.load(std::memory_order_relaxed);
        p.reverbPreDelayMs = mSongSpace.reverbPreDelayMs.load(std::memory_order_relaxed);
        p.reverbLowCutHz = mSongSpace.reverbLowCutHz.load(std::memory_order_relaxed);
        p.reverbHighCutHz = mSongSpace.reverbHighCutHz.load(std::memory_order_relaxed);
        p.delayReturn = mSongSpace.delayReturn.load(std::memory_order_relaxed);
        p.delayTimeMs = mSongSpace.delayTimeMs.load(std::memory_order_relaxed);
        p.delayFeedback = mSongSpace.delayFeedback.load(std::memory_order_relaxed);
        return p;
    }

    /// Control; el llamador toma mSongBusCtlMutex. Solo crece, y el RT no la lee hasta ver el bus.
    /// El bus crece con los buffers (sin reiniciarse): el guardia del bloque compara con los dos.
    void sizeSongBusBuffers(int maxBlockFrames) {
        const int frames = std::max(maxBlockFrames, mSongBusMaxFrames.load(std::memory_order_relaxed));
        mSongBusMaxFrames.store(frames, std::memory_order_relaxed);
        if (wm::ISongSpaceBus* bus = mSongBus.load(std::memory_order_acquire)) bus->reserveSpaceBus(frames);
        const size_t needed = static_cast<size_t>(frames) * 2;
        if (mSongSendBuf.size() < needed) mSongSendBuf.resize(needed, 0.0f);
        if (mSongFxBuf.size() < needed) mSongFxBuf.resize(needed, 0.0f);
        if (mSongScratch.size() < needed) mSongScratch.resize(needed, 0.0f);
    }

    /// Cierra el bloque abierto por beginBlock(): publica seccion y lo que queda en uso.
    void endLooperBlock() {
        if (!mBlockOpen) return;
        mSong.endSongBlock();
        mBlockOpen = false;
        mSongBlockActive = false;
    }

    /**
     * @brief El ramp del master para ESTE bloque, sin avanzar el smoother.
     *
     * Puro a propósito: `mixFxTracks()` y `process()` corren en el mismo bloque y
     * los dos necesitan el mismo ramp. Si cada uno avanzara el smoother, el master
     * llegaría a su destino al doble de velocidad — la misma clase de defecto que
     * mezclar una pista dos veces. El smoother lo avanza un solo punto: `process()`.
     */
    void masterRampFor(int numFrames, float& gainStart, float& gainEnd) const {
        gainStart = mMasterVolSmoother.load(std::memory_order_relaxed);
        const float target = mMasterVolume.load(std::memory_order_acquire);
        constexpr float kSmooth = 0.995f;
        // Cerrada del one-pole tras numFrames pasos: y_n = α^n·y_0 + (1-α^n)·target
        const float alphaPow = std::pow(kSmooth, static_cast<float>(numFrames));
        gainEnd = alphaPow * gainStart + (1.0f - alphaPow) * target;
    }

    std::vector<float> mLooperMixBuf;
    std::vector<float> mFxBusBuf;      // REQ-007: bus de las pistas ruteadas a la cadena

    // Sample rate (kept in sync with engine via setSampleRate()).
    std::atomic<int> mSampleRate{48000};

    // WD-1.1 — cuenta los crecimientos del mix buffer en el thread de audio.
    // Reemplaza al LOOPER_LOGE que habia junto al resize. Se lee con
    // getMixBufGrownOnRt() desde el thread de control.
    wma::RtCounter mMixBufGrownOnRt;
    wma::RtCounter mFxBusGrownOnRt;      // REQ-007: idem, para el bus de efectos

    // Metronome / count-in click generator (self-contained, RT-safe).
    wm::MetronomeClick mClick;

};
