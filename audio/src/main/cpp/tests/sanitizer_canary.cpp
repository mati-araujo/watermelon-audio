// ============================================================================
// El canario de los sanitizers locales (MINI-056 D5). NO es un test de la
// suite: CMake lo compila solo cuando hay WMA_TESTS_SANITIZE, con los MISMOS
// flags que la suite, y no lo registra en ctest. Lo corre
// scripts/test-sanitizer-builds.sh contra un build-san/<config> REUSADO, para
// probar que un build incremental sigue instrumentado y detectando:
//
//   sanitizer_canary ninguno         # control: sale en 0
//   sanitizer_canary race            # carrera de datos sembrada: TSan la ve
//   sanitizer_canary heap-overflow   # desborde de heap sembrado: ASan lo ve
//
// Las dos mutaciones son deliberadas y solo corren si se las pide por nombre.
// ============================================================================
#include <cstdio>
#include <cstring>
#include <thread>

namespace {

int gShared = 0;  // sin atomic ni lock, a proposito

int race() {
    std::thread t([] { gShared = 1; });
    gShared = 2;  // escritura concurrente sin happens-before con la del thread
    t.join();
    return gShared == 0 ? 1 : 0;
}

int heapOverflow() {
    int* p = new int[4];
    volatile int i = 4;  // volatile: que el compilador no lo vea ni lo pliegue
    p[i] = 1;
    const int v = p[0];
    delete[] p;
    return v;
}

}  // namespace

int main(int argc, char** argv) {
    if (argc != 2) {
        std::fprintf(stderr, "uso: %s ninguno|race|heap-overflow\n", argv[0]);
        return 2;
    }
    if (std::strcmp(argv[1], "ninguno") == 0) return 0;
    if (std::strcmp(argv[1], "race") == 0) return race();
    if (std::strcmp(argv[1], "heap-overflow") == 0) return heapOverflow();
    std::fprintf(stderr, "mutacion desconocida: %s\n", argv[1]);
    return 2;
}
