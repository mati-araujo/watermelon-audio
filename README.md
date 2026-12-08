# Watermelon Audio

Real-time synthesis and DSP effects engine. C++20 core, Kotlin Multiplatform API.
Targets **Android** (Oboe / libusb), **iOS** (CoreAudio) and **desktop JVM**.

**Watermelon Studios** — *Make sound. See sound. Feel sound.*

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
![C++](https://img.shields.io/badge/C%2B%2B-20-00599C.svg)
![Platforms](https://img.shields.io/badge/Platforms-Android%20%7C%20iOS%20%7C%20JVM-3DDC84.svg)

> Versions, pins and measured counts are deliberately **not** written here: they drift.
> Current release → [CHANGELOG.md](CHANGELOG.md). Toolchain → [docs/dev/mapa-y-stack.md](docs/dev/mapa-y-stack.md).
> All documentation, by audience → [docs/README.md](docs/README.md).

## Features

- **Low latency** — Oboe (AAudio/OpenSL ES) on Android, CoreAudio on iOS; the audio callback is lock-free and allocation-free.
- **Synth engines** — classic oscillators, FM, Karplus-Strong, Supersaw, Wavetable, Granular, SoundFont (SF2/SF3 via a TinySoundFont fork).
- **Effects** — filter, delays, reverbs (hall, plate, spring, shimmer, riser), chorus, phaser, distortion, amp + cabinet, compressor, vocoder, decimators and more (see `EffectType`).
- **Voices** — VoicePool with stealing strategies, ADSR, dual-touch and multi-touch.
- **Looper** — multi-track (16 hardware tracks), loop regions, overdub, WAV import/export.
- **Tuner** — lock-free analysis thread (phase slope, strobe, inharmonicity); accuracy contract in [docs/tuner/accuracy_contract.md](docs/tuner/accuracy_contract.md).
- **Offline rendering** — songs and mixes rendered off the RT thread ([docs/dev/render-offline.md](docs/dev/render-offline.md)).
- **USB audio** — libusb backend for UAC interfaces (Android).
- **Pure C API** — `watermelon_audio.h`, the same engine behind JNI (Android/JVM) and cinterop (iOS).

## Architecture

```mermaid
flowchart TB
  app["Consumer app (NoisyPad)"] --> api
  subgraph kotlin["Kotlin Multiplatform"]
    api["commonMain — AudioEngine, IEffectManager, ITuner, factories, StateFlow"]
    jvm["jvmSharedMain — AudioNativeBridge (JNI)"]
    ios["iosMain — IosAudioBridge (cinterop)"]
    api --> jvm & ios
  end
  jvm --> capi
  ios --> capi
  capi["C API — watermelon_audio.h (pure C)"] --> core
  subgraph cpp["C++20 engine"]
    core["core — AudioEngine facade + subsystems"]
    core --> dsp["dsp"] & fx["effects"] & eng["engines"] & voice["voice"] & loop["looper"] & ana["analysis (tuner)"]
  end
  core --> be["backends — Oboe · libusb · CoreAudio · desktop"]
```

The RT thread never enters Kotlin: state leaves the engine by polling or lock-free queues.
Per-file map: [docs/dev/arquitectura.md](docs/dev/arquitectura.md).

## Installation

GitHub Packages. Consume the **KMP coordinate** `com.watermellonstudios:audio`
(`audio-android` is only the Android AAR).

```kotlin
// settings.gradle.kts
dependencyResolutionManagement {
    repositories {
        maven {
            url = uri("https://maven.pkg.github.com/mati-araujo/watermelon-audio")
            credentials {
                username = providers.gradleProperty("gpr.user").orNull
                password = providers.gradleProperty("gpr.key").orNull
            }
        }
    }
}

// build.gradle.kts — <version>: latest entry of CHANGELOG.md
dependencies {
    implementation("com.watermellonstudios:audio:<version>")
}
```

Local development against NoisyPad (composite build or `publishToMavenLocal`): [CONTRIBUTING.md](CONTRIBUTING.md).

## Quick start

```kotlin
val engine = AudioEngineFactory.create()           // config tuned to the device
// or: AudioEngineFactory.create(AudioEngineConfig.builder().logger(myLogger).build())

scope.launch {
    engine.start().getOrThrow()                    // suspend, returns Result<Unit>

    engine.setOscillator(OscillatorType.SAW)
    engine.setXY(0.5f, 0.7f)                       // lock-free: frequency, amplitude
    engine.setMasterVolume(0.8f)

    if (engine.addEffect(EffectType.REVERB)) {
        engine.setEffectParameter(0, EffectParameter.ReverbDecay.id, 3f)
    }

    engine.state.collect { state -> render(state) } // StateFlow<AudioState>
}

engine.release()
```

## Building

```bash
./gradlew :audio:assembleDebug        # 4 ABIs, needs the NDK
bash scripts/run-cpp-tests.sh         # C++ host suite, no NDK / device
bash scripts/gate.sh                  # everything CI checks on macOS (see CLAUDE.md)
```

## Thread safety

- Every Kotlin API method is callable from any thread.
- Audio callback: lock-free, zero allocations, atomic parameters — enforced by `scripts/check-rt-safety.py`.
- Real-time params (`setXY`, `setFrequencyAndAmplitude`) take no lock.

## Dependencies

Native code vendored or fetched by pinned hash: [audio/src/main/cpp/thirdparty/VENDORED.md](audio/src/main/cpp/thirdparty/VENDORED.md)
(Oboe, pffft, TinySoundFont fork, libusb, googletest). Kotlin/AndroidX: `gradle/libs.versions.toml`.

## License

[MIT](LICENSE). Copyright (c) 2026 Matías Araujo (Watermelon Studios).
