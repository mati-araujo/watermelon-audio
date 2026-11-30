/**
 * @file fuzz_tsf_load.cpp
 * @brief REQ-048 S3 (AC-048.6): libFuzzer sobre el camino del motor para un SoundFont.
 *
 * Que recorre: `EnginePath.h`. No entra al build normal ni a `gate.sh`; se configura con
 * `-DWMA_FUZZ=ON` y lo corre `.github/workflows/fuzz.yml`, que fija los flags (`-max_len`,
 * `-timeout`, los limites de memoria). Un crash, un OOM, un timeout y una fuga son un hallazgo.
 */
#include <cstddef>
#include <cstdint>

#include "tests/fuzz/EnginePath.h"
#include "tests/fuzz/RiffMutator.h"

extern "C" std::size_t LLVMFuzzerCustomMutator(std::uint8_t* data, std::size_t size,
                                               std::size_t maxSize, unsigned int seed) {
    return wma::fuzz::riff::mutate(data, size, maxSize, seed);
}

extern "C" int LLVMFuzzerTestOneInput(const std::uint8_t* data, std::size_t size) {
    wma::fuzz::runEnginePath(data, size);
    return 0;
}
