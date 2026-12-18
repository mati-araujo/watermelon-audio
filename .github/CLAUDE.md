# CI — trampas locales

- `.github/local-gate.json` lo escribe `scripts/gate.sh` y NADIE MAS (ver el `CLAUDE.md` raiz).
  Si choca en un merge, se toma la de master y se re-corre el gate.
- Las atestadas son cuatro (`build`, `ios`, `cpp-tests-macos`, `windows-cross`). En el PR, `changes` las
  consulta (las tres primeras) y salta `build` y `cpp-tests-macos` (sólo en una cabeza de este repo con el filtro decidido;
  en un PR de fork corren); `ios` no corre en el runner (`ios-en-runner`) con el filtro decidido (si el PR toca la guarda,
  el filtro va a `todas guarda` y `ios` corre) y `windows-cross` corre si esta afectada. En `push: master` corre lo afectado, cada celda contra su base. Los tres de ubuntu (`cpp-tests`, `-asan`, `-tsan`) nunca se atestan, y con
  las demas atestadas **son el camino critico** de un PR atestado. Diseño:
  `docs/ci/local_first.md` (§2).
- `assembleWatermelonXCFramework` corre sólo en push a master (`if: github.event_name !=
  'pull_request'`), no en el PR: ver `harness/CLAUDE.md`.
- `detect_leaks=1` vale en ubuntu, no en macOS (rompe el discovery de gtest).
- Un pin (Xcode, SHA de action, java-version) tiene UNA fuente: `scripts/check-dep-pins.py`.
