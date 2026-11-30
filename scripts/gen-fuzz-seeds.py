#!/usr/bin/env python3
"""REQ-048 S3 (3.6): el corpus semilla del fuzzer del camino del motor.

    python3 scripts/gen-fuzz-seeds.py --out <dir>

Escribe en <dir>:

* `legit_*`: SoundFont chicos y legitimos, armados aca, que llegan al note-on y al render:
  SF2 (uno basico, uno con loop, uno con zonas globales, rangos y moduladores) y SF3 / smpo
  armados sobre el Ogg del control del decoder (`testdata/sf3-decoder-control/sine441.ogg`).
* `hostile_*`: cada archivo del corpus hostil versionado (`testdata/hostile/`, sin las
  subcarpetas); un `.ogg` suelto va envuelto en un `.sf3`.

No se versiona ningun binario generado: el build de la suite de host lo corre
(`FuzzSeedCorpus` lo re-ejecuta) y el workflow `fuzz.yml` tambien. Salida determinista.
Todo archivo mide menos que el `-max_len` del fuzzer, que recorta lo que lo pasa.
"""

import argparse
import math
import shutil
import struct
import sys
from pathlib import Path

CPP = Path(__file__).resolve().parent.parent / "audio/src/main/cpp"
HOSTILE = CPP / "core/tests/testdata/hostile"
CONTROL_OGG = CPP / "core/tests/testdata/sf3-decoder-control/sine441.ogg"
CONTROL_FRAMES = 11072  # los frames que declara el Ogg (MANIFEST del control)
MAX_SEED_BYTES = 65536  # el -max_len de fuzz.yml

# Generadores (SF2 §8.1.2)
PAN, ATTACK_VOL, INSTRUMENT, KEY_RANGE, VEL_RANGE = 17, 34, 41, 43, 44
ATTENUATION, SAMPLE_ID, SAMPLE_MODES = 48, 53, 54


def chunk(fourcc, data):
    return fourcc.encode() + struct.pack("<I", len(data)) + data + (b"\0" if len(data) % 2 else b"")


def name20(text):
    return text.encode()[:19].ljust(20, b"\0")


def rng(lo, hi):
    return lo | (hi << 8)


def bags(zones, gens, mods):
    """Aplana las zonas [(gens, mods)] sobre las listas `gens`/`mods`; devuelve sus bags."""
    out = []
    for zone_gens, zone_mods in zones:
        out.append(struct.pack("<HH", len(gens), len(mods)))
        gens.extend(struct.pack("<HH", op, amount & 0xFFFF) for op, amount in zone_gens)
        mods.extend(struct.pack("<HHhHH", *m) for m in zone_mods)
    return out


def sound_font(presets, instruments, samples, smpl, smpl_id="smpl"):
    """presets/instruments: [(nombre, [zona])]; samples: [dict] de `shdr`; smpl: bytes."""
    phdr, pbag, pgen, pmod, inst, ibag, igen, imod = [], [], [], [], [], [], [], []
    for number, (name, zones) in enumerate(presets):
        phdr.append(name20(name) + struct.pack("<HHHIII", number, 0, len(pbag), 0, 0, 0))
        pbag.extend(bags(zones, pgen, pmod))
    phdr.append(name20("EOP") + struct.pack("<HHHIII", 0, 0, len(pbag), 0, 0, 0))
    for name, zones in instruments:
        inst.append(name20(name) + struct.pack("<H", len(ibag)))
        ibag.extend(bags(zones, igen, imod))
    inst.append(name20("EOI") + struct.pack("<H", len(ibag)))
    # Los terminales de bags, generadores y moduladores.
    pbag.append(struct.pack("<HH", len(pgen), len(pmod)))
    ibag.append(struct.pack("<HH", len(igen), len(imod)))
    pgen.append(bytes(4))
    igen.append(bytes(4))
    pmod.append(bytes(10))
    imod.append(bytes(10))

    shdr = [
        name20(s.get("name", "s")) + struct.pack(
            "<IIIIIBbHH", s["start"], s["end"], s["loop_start"], s["loop_end"], 44100, 60, 0, 0, s["type"])
        for s in samples
    ]
    eos_start = len(smpl) // 2 if any(s.get("eos_at_end") for s in samples) else 0
    shdr.append(name20("EOS") + struct.pack("<IIIIIBbHH", eos_start, 0, 0, 0, 0, 0, 0, 0, 0))

    pdta = b"pdta" + b"".join(
        chunk(cid, b"".join(records))
        for cid, records in (("phdr", phdr), ("pbag", pbag), ("pmod", pmod), ("pgen", pgen), ("inst", inst),
                             ("ibag", ibag), ("imod", imod), ("igen", igen), ("shdr", shdr)))
    info = b"INFO" + chunk("ifil", struct.pack("<HH", 3 if samples[0]["type"] & 0x10 else 2, 1))
    sdta = b"sdta" + chunk(smpl_id, smpl)
    return chunk("RIFF", b"sfbk" + chunk("LIST", info) + chunk("LIST", sdta) + chunk("LIST", pdta))


def sine_pcm(frames):
    """Senoide de 441 Hz y, despues, los 46 puntos en cero que pide el spec (§6)."""
    wave = [int(round(16383 * math.sin(2 * math.pi * 441 * n / 44100))) for n in range(frames)]
    return struct.pack("<%dh" % (frames + 46), *(wave + [0] * 46))


def pcm_sample(start, frames, loop=(8, 504)):
    return {"start": start, "end": start + frames, "loop_start": start + loop[0],
            "loop_end": start + loop[1], "type": 1}


def one_zone_font(samples, smpl, extra_gens=(), smpl_id="smpl"):
    zones = [(list(extra_gens) + [(SAMPLE_ID, i)], []) for i in range(len(samples))]
    return sound_font([("p", [([(INSTRUMENT, 0)], [])])], [("i", zones)], samples, smpl, smpl_id)


def zones_and_modulators_font():
    """Zonas globales (sin rangos), dos zonas de preset y dos de instrumento con rangos, y
    moduladores en los cuatro ambitos."""
    velocity_to_attenuation = (0x0502, ATTENUATION, 480, 0, 0)
    key_to_filter = (0x0003, 8, -1200, 0, 0)
    smpl = sine_pcm(512) + sine_pcm(512)
    samples = [pcm_sample(0, 512), pcm_sample(558, 512)]
    instrument = ("i", [
        ([(PAN, -100), (ATTACK_VOL, -7000)], [velocity_to_attenuation]),      # global
        ([(KEY_RANGE, rng(0, 59)), (VEL_RANGE, rng(1, 127)), (SAMPLE_ID, 0)], [key_to_filter]),
        ([(KEY_RANGE, rng(60, 127)), (SAMPLE_MODES, 1), (SAMPLE_ID, 1)], []),
    ])
    preset = ("p", [
        ([(ATTENUATION, 20)], [key_to_filter]),                               # global
        ([(KEY_RANGE, rng(0, 71)), (INSTRUMENT, 0)], [velocity_to_attenuation]),
        ([(KEY_RANGE, rng(72, 127)), (INSTRUMENT, 0)], []),
    ])
    return sound_font([preset], [instrument], samples, smpl)


def ogg_font(ogg, copies=1, eos_at_end=False, tail=0):
    """Un `.sf3` con `copies` muestras sobre el mismo Ogg; `start`/`end` en bytes."""
    smpl = ogg + (b"\0" if len(ogg) % 2 else b"") + bytes(tail)
    samples = [{"start": 0, "end": len(ogg), "loop_start": 8, "loop_end": 4096, "type": 0x11,
                "eos_at_end": eos_at_end} for _ in range(copies)]
    return one_zone_font(samples, smpl)


def smpo_font(ogg):
    """`.sfo`: todo el `smpl` es un solo stream Ogg; `start`/`end` en muestras."""
    sample = {"start": 0, "end": CONTROL_FRAMES, "loop_start": 8, "loop_end": 4096, "type": 1}
    return one_zone_font([sample], ogg, smpl_id="smpo")


def legit_seeds(ogg):
    pcm = sine_pcm(512)
    return {
        "legit_basic.sf2": one_zone_font([pcm_sample(0, 512)], pcm),
        "legit_loop.sf2": one_zone_font([pcm_sample(0, 512)], pcm, extra_gens=[(SAMPLE_MODES, 1)]),
        "legit_zones_mods.sf2": zones_and_modulators_font(),
        "legit_sf3_sine.sf3": ogg_font(ogg),
        "legit_sf3_two_samples.sf3": ogg_font(ogg, copies=2),
        "legit_sf3_eos_at_end.sf3": ogg_font(ogg, eos_at_end=True, tail=20000),
        "legit_smpo.sf3": smpo_font(ogg),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", required=True, type=Path)
    out = parser.parse_args().out

    ogg = CONTROL_OGG.read_bytes()
    seeds = legit_seeds(ogg)
    for path in sorted(HOSTILE.iterdir()):
        if not path.is_file() or path.name == "MANIFEST.txt":
            continue
        if path.suffix == ".ogg":
            seeds["hostile_%s.sf3" % path.stem] = ogg_font(path.read_bytes())
        else:
            seeds["hostile_" + path.name] = path.read_bytes()

    too_big = sorted(n for n, data in seeds.items() if len(data) > MAX_SEED_BYTES)
    if too_big:
        sys.exit("gen-fuzz-seeds: pasan el -max_len de %d bytes: %s" % (MAX_SEED_BYTES, ", ".join(too_big)))

    # Se rehace entero: una semilla que dejo de generarse no puede quedar de una corrida anterior.
    if out.exists():
        stale = [p for p in out.iterdir() if not p.name.startswith(("legit_", "hostile_"))]
        if stale:
            sys.exit("gen-fuzz-seeds: %s tiene archivos que no son semillas (%s): no lo toco"
                     % (out, stale[0].name))
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for name, data in seeds.items():
        (out / name).write_bytes(data)
    print("gen-fuzz-seeds: %d semillas en %s" % (len(seeds), out))


if __name__ == "__main__":
    main()
