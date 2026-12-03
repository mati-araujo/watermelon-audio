#pragma once

#include <cstdint>
#include <mutex>

#include "engines/SoundFontManager.h"
#include "tsf.h"

/**
 * El unico friend de `SoundFontManager` para los tests. Vive en un header porque lo usan varios `.cpp` del MISMO
 * ejecutable (`core_tests`): definirlo distinto en cada uno seria una violacion de ODR (MINI-066 D3-a).
 */
struct SoundFontManagerTestAccess {
    // `parseFont` es privado y su unico llamador publico castea a int.
    static ActiveFont* parseFont(SoundFontManager& m, const void* data, size_t size) { return m.parseFont(data, size); }

    /** MINI-066 D8 — la generacion del font activo (0 sin font), sin un getter publico. */
    static uint64_t activeGeneration(SoundFontManager& m) {
        std::lock_guard<std::mutex> lock(m.mLoadMutex);
        const ActiveFont* f = m.mActiveSF.load(std::memory_order_acquire);
        return f ? f->generation : 0;
    }

    /**
     * MINI-066 D3 — el ABA de la identidad del font, simulado de forma determinista. Publica un `ActiveFont` NUEVO
     * que envuelve **el mismo `tsf`** que el activo, devuelto antes al estado en que lo deja la reserva de un font
     * recien publicado (canales en el preset 0, R-MOT-56). Para el engine es lo mismo que un `tsf` nuevo que cayo en la
     * direccion de uno liberado: igual puntero, canales en 0. Forzar el reuso real del `malloc` no es determinista
     * (depende del allocator, y la cuarentena de ASan lo impide a proposito).
     *
     * Publica por `publishAndRetire`, el mismo camino (y el mismo estampado) que la carga y el re-rate. El `sf` del
     * viejo se desengancha antes, asi el retiro no lo cierra (`tsf_close(NULL)` no hace nada).
     *
     * Hilo de control, sin el audio corriendo (lo usan tests de un solo hilo).
     */
    static bool republishSameTsf(SoundFontManager& m) {
        std::lock_guard<std::mutex> lock(m.mLoadMutex);
        ActiveFont* old = m.mActiveSF.load(std::memory_order_acquire);
        if (!old || !old->sf) return false;
        tsf* sf = old->sf;
        tsf_reset(sf);  // libera los canales: la reserva los vuelve a crear en el preset 0
        if (!SoundFontManager::reserveAudioState(sf)) return false;
        ActiveFont* again = new ActiveFont{sf, old->modulators};
        old->sf = nullptr;
        m.publishAndRetire(again);
        return true;
    }
};
