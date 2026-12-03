/* TinySoundFont - v0.9 - SoundFont2 synthesizer - https://github.com/schellingb/TinySoundFont
                                     no warranty implied; use at your own risk
   Do this:
      #define TSF_IMPLEMENTATION
   before you include this file in *one* C or C++ file to create the implementation.
   // i.e. it should look like this:
   #include ...
   #include ...
   #define TSF_IMPLEMENTATION
   #include "tsf.h"

   [OPTIONAL] #define TSF_NO_STDIO to remove stdio dependency
   [OPTIONAL] #define TSF_MALLOC, TSF_REALLOC, and TSF_FREE to avoid stdlib.h
   [OPTIONAL] #define TSF_MEMCPY, TSF_MEMSET to avoid string.h
   [OPTIONAL] #define TSF_POW, TSF_POWF, TSF_EXPF, TSF_LOG, TSF_TAN, TSF_LOG10, TSF_SQRT to avoid math.h

   NOT YET IMPLEMENTED
     - (watermelon-audio REQ-040: ChorusEffectsSend y ReverbEffectsSend SI, via tsf_render_float_sends)
     - Better low-pass filter without lowering performance too much
     - Support for modulators

   LICENSE (MIT)

   Copyright (C) 2017-2025 Bernhard Schelling
   Based on SFZero, Copyright (C) 2012 Steve Folta (https://github.com/stevefolta/SFZero)

   Permission is hereby granted, free of charge, to any person obtaining a copy of this
   software and associated documentation files (the "Software"), to deal in the Software
   without restriction, including without limitation the rights to use, copy, modify, merge,
   publish, distribute, sublicense, and/or sell copies of the Software, and to permit persons
   to whom the Software is furnished to do so, subject to the following conditions:

   The above copyright notice and this permission notice shall be included in all
   copies or substantial portions of the Software.

   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
   INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR
   PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
   LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT,
   TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE
   USE OR OTHER DEALINGS IN THE SOFTWARE.

*/

#ifndef TSF_INCLUDE_TSF_INL
#define TSF_INCLUDE_TSF_INL

#ifdef __cplusplus
extern "C" {
#  define CPP_DEFAULT0 = 0
#else
#  define CPP_DEFAULT0
#endif

//define this if you want the API functions to be static
#ifdef TSF_STATIC
#define TSFDEF static
#else
#define TSFDEF extern
#endif

// The load functions will return a pointer to a struct tsf which all functions
// thereafter take as the first parameter.
// On error the tsf_load* functions will return NULL most likely due to invalid
// data (or if the file did not exist in tsf_load_filename).
typedef struct tsf tsf;

#ifndef TSF_NO_STDIO
// Directly load a SoundFont from a .sf2 file path
TSFDEF tsf* tsf_load_filename(const char* filename);
#endif

// Load a SoundFont from a block of memory
TSFDEF tsf* tsf_load_memory(const void* buffer, int size);

// Stream structure for the generic loading
struct tsf_stream
{
	// Custom data given to the functions as the first parameter
	void* data;

	// Function pointer will be called to read 'size' bytes into ptr (returns number of read bytes)
	int (*read)(void* data, void* ptr, unsigned int size);

	// Function pointer will be called to skip ahead over 'count' bytes (returns 1 on success, 0 on error)
	int (*skip)(void* data, unsigned int count);
};

// Generic SoundFont loading method using the stream structure above
TSFDEF tsf* tsf_load(struct tsf_stream* stream);

// Copy a tsf instance from an existing one, use tsf_close to close it as well.
// All copied tsf instances and their original instance are linked, and share the underlying soundfont.
// This allows loading a soundfont only once, but using it for multiple independent playbacks.
// (This function isn't thread-safe without locking.)
TSFDEF tsf* tsf_copy(tsf* f);

// Free the memory related to this tsf instance
TSFDEF void tsf_close(tsf* f);

// Stop all playing notes immediately and reset all channel parameters
TSFDEF void tsf_reset(tsf* f);

// Returns the preset index from a bank and preset number, or -1 if it does not exist in the loaded SoundFont
TSFDEF int tsf_get_presetindex(const tsf* f, int bank, int preset_number);

// Returns the number of presets in the loaded SoundFont
TSFDEF int tsf_get_presetcount(const tsf* f);

// Returns the name of a preset index >= 0 and < tsf_get_presetcount()
TSFDEF const char* tsf_get_presetname(const tsf* f, int preset_index);

// Returns the name of a preset by bank and preset number
TSFDEF const char* tsf_bank_get_presetname(const tsf* f, int bank, int preset_number);

// Supported output modes by the render methods
enum TSFOutputMode
{
	// Two channels with single left/right samples one after another
	TSF_STEREO_INTERLEAVED,
	// Two channels with all samples for the left channel first then right
	TSF_STEREO_UNWEAVED,
	// A single channel (stereo instruments are mixed into center)
	TSF_MONO
};

// Thread safety:
//
// 1. Rendering / voices:
//
// Your audio output which calls the tsf_render* functions will most likely
// run on a different thread than where the playback tsf_note* functions
// are called. In which case some sort of concurrency control like a
// mutex needs to be used so they are not called at the same time.
// Alternatively, you can pre-allocate a maximum number of voices that can
// play simultaneously by calling tsf_set_max_voices after loading.
// That way memory re-allocation will not happen during tsf_note_on and
// TSF should become mostly thread safe.
// There is a theoretical chance that ending notes would negatively influence
// a voice that is rendering at the time but it is hard to say.
// Also be aware, this has not been tested much.
//
// 2. Channels:
//
// Calls to tsf_channel_set_... functions may allocate new channels
// if no channel with that number was previously used. Make sure to
// create all channels at the beginning as required if you call tsf_render*
// from a different thread.

// Setup the parameters for the voice render methods
//   outputmode: if mono or stereo and how stereo channel data is ordered
//   samplerate: the number of samples per second (output frequency)
//   global_gain_db: volume gain in decibels (>0 means higher, <0 means lower)
TSFDEF void tsf_set_output(tsf* f, enum TSFOutputMode outputmode, int samplerate, float global_gain_db CPP_DEFAULT0);

// Set the global gain as a volume factor
//   global_gain: the desired volume where 1.0 is 100%
TSFDEF void tsf_set_volume(tsf* f, float global_gain);

// Set the maximum number of voices to play simultaneously
// Depending on the soundfond, one note can cause many new voices to be started,
// so don't keep this number too low or otherwise sounds may not play.
//   max_voices: maximum number to pre-allocate and set the limit to
//   (tsf_set_max_voices returns 0 if allocation failed, otherwise 1)
TSFDEF int tsf_set_max_voices(tsf* f, int max_voices);

// Start playing a note
//   preset_index: preset index >= 0 and < tsf_get_presetcount()
//   key: note value between 0 and 127 (60 being middle C)
//   vel: velocity as a float between 0.0 (equal to note off) and 1.0 (full)
//   bank: instrument bank number (alternative to preset_index)
//   preset_number: preset number (alternative to preset_index)
//   (tsf_note_on returns 0 if the allocation of a new voice failed, otherwise 1)
//   (tsf_bank_note_on returns 0 if preset does not exist or allocation failed, otherwise 1)
TSFDEF int tsf_note_on(tsf* f, int preset_index, int key, float vel);
TSFDEF int tsf_bank_note_on(tsf* f, int bank, int preset_number, int key, float vel);

// Stop playing a note
//   (bank_note_off returns 0 if preset does not exist, otherwise 1)
TSFDEF void tsf_note_off(tsf* f, int preset_index, int key);
TSFDEF int  tsf_bank_note_off(tsf* f, int bank, int preset_number, int key);

// Stop playing all notes (end with sustain and release)
TSFDEF void tsf_note_off_all(tsf* f);

// Returns the number of active voices
TSFDEF int tsf_active_voice_count(tsf* f);

// watermelon-audio (MINI-063, D1/D2): lo que un note-on puede hacer sin importar el font. Sin #ifndef: no se tocan desde afuera
// (SoundFontNoteOn.h ata `kMaxVoicesPerNoteOn` a la segunda con un static_assert). 4 096 por la regla de D2 (g42: 16 384 daba 926 us,
// 4 096 da 504; el piso de arrancar voces con moduladores sigue sobre 267 us y es de MINI-065). El catalogo usa <= 720.
#define TSF_MAX_REGIONS_PER_PRESET 4096
#define TSF_MAX_REGIONS_PER_NOTE_ON 16

// Render output samples into a buffer
// You can either render as signed 16-bit values (tsf_render_short) or
// as 32-bit float values (tsf_render_float)
//   buffer: target buffer of size samples * output_channels * sizeof(type)
//   samples: number of samples to render
//   flag_mixing: if 0 clear the buffer first, otherwise mix into existing data
TSFDEF void tsf_render_short(tsf* f, short* buffer, int samples, int flag_mixing CPP_DEFAULT0);
TSFDEF void tsf_render_float(tsf* f, float* buffer, int samples, int flag_mixing CPP_DEFAULT0);
// watermelon-audio (REQ-040): render + los dos buses de sends (mono, `samples` cada uno).
TSFDEF void tsf_render_float_sends(tsf* f, float* buffer, float* reverbBus, float* chorusBus, int samples, int flag_mixing CPP_DEFAULT0);

// Higher level channel based functions, set up channel parameters
//   channel: channel number
//   preset_index: preset index >= 0 and < tsf_get_presetcount()
//   preset_number: preset number (alternative to preset_index)
//   flag_mididrums: 0 for normal channels, otherwise apply MIDI drum channel rules
//   bank: instrument bank number (alternative to preset_index)
//   pan: stereo panning value from 0.0 (left) to 1.0 (right) (default 0.5 center)
//   volume: linear volume scale factor (default 1.0 full)
//   pitch_wheel: pitch wheel position 0 to 16383 (default 8192 unpitched)
//   pitch_range: range of the pitch wheel in semitones (default 2.0, total +/- 2 semitones)
//   tuning: tuning of all playing voices in semitones (default 0.0, standard (A440) tuning)
//   flag_sustain: 0 to end notes that were held sustained and disable holding sustain otherwise enable it
//   (tsf_set_preset_number and set_bank_preset return 0 if preset does not exist, otherwise 1)
//   (tsf_channel_set_... return 0 if a new channel needed allocation and that failed, otherwise 1)
TSFDEF int tsf_channel_set_presetindex(tsf* f, int channel, int preset_index);
TSFDEF int tsf_channel_set_presetnumber(tsf* f, int channel, int preset_number, int flag_mididrums CPP_DEFAULT0);
TSFDEF int tsf_channel_set_bank(tsf* f, int channel, int bank);
TSFDEF int tsf_channel_set_bank_preset(tsf* f, int channel, int bank, int preset_number);
TSFDEF int tsf_channel_set_pan(tsf* f, int channel, float pan);
TSFDEF int tsf_channel_set_volume(tsf* f, int channel, float volume);
TSFDEF int tsf_channel_set_pitchwheel(tsf* f, int channel, int pitch_wheel);
TSFDEF int tsf_channel_set_pitchrange(tsf* f, int channel, float pitch_range);
TSFDEF int tsf_channel_set_tuning(tsf* f, int channel, float tuning);
TSFDEF int tsf_channel_set_sustain(tsf* f, int channel, int flag_sustain);

// Start or stop playing notes on a channel (needs channel preset to be set)
//   channel: channel number
//   key: note value between 0 and 127 (60 being middle C)
//   vel: velocity as a float between 0.0 (equal to note off) and 1.0 (full)
//   (tsf_channel_note_on returns 0 on allocation failure of new voice, otherwise 1)
TSFDEF int tsf_channel_note_on(tsf* f, int channel, int key, float vel);
TSFDEF void tsf_channel_note_off(tsf* f, int channel, int key);
TSFDEF void tsf_channel_note_off_all(tsf* f, int channel); //end with sustain and release
TSFDEF void tsf_channel_sounds_off_all(tsf* f, int channel); //end immediately

// Apply a MIDI control change to the channel (not all controllers are supported!)
//    (tsf_channel_midi_control returns 0 on allocation failure of new channel, otherwise 1)
TSFDEF int tsf_channel_midi_control(tsf* f, int channel, int controller, int control_value);

// Get current values set on the channels
TSFDEF int tsf_channel_get_preset_index(tsf* f, int channel);
TSFDEF int tsf_channel_get_preset_bank(tsf* f, int channel);
TSFDEF int tsf_channel_get_preset_number(tsf* f, int channel);
TSFDEF float tsf_channel_get_pan(tsf* f, int channel);
TSFDEF float tsf_channel_get_volume(tsf* f, int channel);
TSFDEF int tsf_channel_get_pitchwheel(tsf* f, int channel);
TSFDEF float tsf_channel_get_pitchrange(tsf* f, int channel);
TSFDEF float tsf_channel_get_tuning(tsf* f, int channel);

#ifdef __cplusplus
#  undef CPP_DEFAULT0
}
#endif

// end header
// ---------------------------------------------------------------------------------------------------------
#endif //TSF_INCLUDE_TSF_INL

#ifdef TSF_IMPLEMENTATION
#undef TSF_IMPLEMENTATION

// The lower this block size is the more accurate the effects are.
// Increasing the value significantly lowers the CPU usage of the voice rendering.
// If LFO affects the low-pass filter it can be hearable even as low as 8.
#ifndef TSF_RENDER_EFFECTSAMPLEBLOCK
#define TSF_RENDER_EFFECTSAMPLEBLOCK 64
#endif

// When using tsf_render_short, to do the conversion a buffer of a fixed size is
// allocated on the stack. On low memory platforms this could be made smaller.
// Increasing this above 512 should not have a significant impact on performance.
// The value should be a multiple of TSF_RENDER_EFFECTSAMPLEBLOCK.
#ifndef TSF_RENDER_SHORTBUFFERBLOCK
#define TSF_RENDER_SHORTBUFFERBLOCK 512
#endif

// Grace release time for quick voice off (avoid clicking noise)
#define TSF_FASTRELEASETIME 0.01f

#if !defined(TSF_MALLOC) || !defined(TSF_FREE) || !defined(TSF_REALLOC)
#  include <stdlib.h>
#  define TSF_MALLOC  malloc
#  define TSF_FREE    free
#  define TSF_REALLOC realloc
#endif

#if !defined(TSF_MEMCPY) || !defined(TSF_MEMSET)
#  include <string.h>
#  define TSF_MEMCPY  memcpy
#  define TSF_MEMSET  memset
#endif

#if !defined(TSF_POW) || !defined(TSF_POWF) || !defined(TSF_EXPF) || !defined(TSF_LOG) || !defined(TSF_TAN) || !defined(TSF_LOG10) || !defined(TSF_SQRT)
#  include <math.h>
#  if !defined(__cplusplus) && !defined(NAN) && !defined(powf) && !defined(expf) && !defined(sqrtf)
#    define powf (float)pow // deal with old math.h
#    define expf (float)exp // files that come without
#    define sqrtf (float)sqrt // powf, expf and sqrtf
#  endif
#  define TSF_POW     pow
#  define TSF_POWF    powf
#  define TSF_EXPF    expf
#  define TSF_LOG     log
#  define TSF_TAN     tan
#  define TSF_LOG10   log10
#  define TSF_SQRTF   sqrtf
#endif

#ifndef TSF_NO_STDIO
#  include <stdio.h>
#endif

#define TSF_TRUE 1
#define TSF_FALSE 0
#define TSF_BOOL unsigned char
#define TSF_PI 3.14159265358979323846264338327950288
#define TSF_NULL 0

#ifdef __cplusplus
extern "C" {
#endif

typedef char tsf_fourcc[4];
typedef signed char tsf_s8;
typedef unsigned char tsf_u8;
typedef unsigned short tsf_u16;
typedef signed short tsf_s16;
typedef unsigned int tsf_u32;
// watermelon-audio (REQ-048 S5, D12): la contabilidad de la carga es en 64 bits aunque size_t sea de 32.
typedef unsigned long long tsf_u64;
typedef char tsf_char20[20];

#define TSF_FourCCEquals(value1, value2) (value1[0] == value2[0] && value1[1] == value2[1] && value1[2] == value2[2] && value1[3] == value2[3])

struct tsf
{
	struct tsf_preset* presets;
	float* fontSamples;
	struct tsf_voice* voices;
	struct tsf_channels* channels;

	int presetNum;
	int voiceNum;
	int maxVoiceNum;
	unsigned int voicePlayIndex;

	enum TSFOutputMode outputmode;
	float outSampleRate;
	float globalGainDB;
	// watermelon-audio (REQ-040): los dos buses de sends, MONO, del render en curso. Los fija
	// tsf_render_float_sends para la duracion de la llamada; en NULL el render es byte a byte el
	// de siempre. Cada voz suma `val * gainMono * send` — la voz ya atenuada por velocity,
	// initialAttenuation, envolvente y ganancia del canal (la expresion por toque), sin paneo:
	// es lo que FluidSynth manda a sus unidades (fluid_rvoice_mixer: el send es sobre la voz
	// mono, y la unidad la abre a estereo).
	float* sendReverbBus;
	float* sendChorusBus;
	int* refCount;
	// watermelon-audio (REQ-048 S5, D9): lo que este font tiene vivo (muestras, presets, regiones, struct); `tsf_ext_load_headroom`
	// descuenta esto del techo T para el lector de moduladores.
	tsf_u64 residentBytes;
};

// watermelon-audio (REQ-048 S2, F11 de S0): los callbacks de stream reciben `void*` y castean
// adentro. Antes eran `FILE*`/`tsf_stream_memory*` y se guardaban en `tsf_stream` con un cast de
// puntero a funcion: llamar a una funcion por un puntero de otro tipo es UB ([expr.call]/6,
// C11 6.3.2.3p8), y clang >= 17 lo reporta con -fsanitize=function en CADA carga (tsf.h:520), lo
// que tapaba todo lo demas al fuzzear. Sin casts, el compilador verifica las firmas.
#ifndef TSF_NO_STDIO
static int tsf_stream_stdio_read(void* f, void* ptr, unsigned int size) { return (int)fread(ptr, 1, size, (FILE*)f); }
static int tsf_stream_stdio_skip(void* f, unsigned int count) { return !fseek((FILE*)f, count, SEEK_CUR); }
TSFDEF tsf* tsf_load_filename(const char* filename)
{
	tsf* res;
	struct tsf_stream stream = { TSF_NULL, &tsf_stream_stdio_read, &tsf_stream_stdio_skip };
	#if __STDC_WANT_SECURE_LIB__
	FILE* f = TSF_NULL; fopen_s(&f, filename, "rb");
	#else
	FILE* f = fopen(filename, "rb");
	#endif
	if (!f)
	{
		//if (e) *e = TSF_FILENOTFOUND;
		return TSF_NULL;
	}
	stream.data = f;
	res = tsf_load(&stream);
	fclose(f);
	return res;
}
#endif

struct tsf_stream_memory { const char* buffer; unsigned int total, pos; };
// watermelon-audio (REQ-048 S4, D7): `if (size)` evita un memcpy con buffer nulo (tsf_load_memory(NULL, 0)), UB aunque copie 0.
static int tsf_stream_memory_read(void* data, void* ptr, unsigned int size) { struct tsf_stream_memory* m = (struct tsf_stream_memory*)data; if (size > m->total - m->pos) size = m->total - m->pos; if (size) TSF_MEMCPY(ptr, m->buffer+m->pos, size); m->pos += size; return size; }
// watermelon-audio (REQ-048 S4, D7): `pos + count` daba la vuelta con un `count` cercano a 4 GB y el skip
// "entraba" en el buffer; se compara contra lo que queda, que nunca es negativo (pos <= total).
static int tsf_stream_memory_skip(void* data, unsigned int count) { struct tsf_stream_memory* m = (struct tsf_stream_memory*)data; if (count > m->total - m->pos) return 0; m->pos += count; return 1; }
TSFDEF tsf* tsf_load_memory(const void* buffer, int size)
{
	struct tsf_stream stream = { TSF_NULL, &tsf_stream_memory_read, &tsf_stream_memory_skip };
	struct tsf_stream_memory f = { 0, 0, 0 };
	// watermelon-audio (REQ-048 S4, D7): un `size` negativo se volvia `total` = 4 GB (el RIFF decidia
	// cuanto leer), y un RIFF que declara mas de lo que el buffer tiene dejaba que cada reserva siguiera
	// lo que el archivo DICE. El `sfbk` se acota al stream: lo que declara el RIFF (sin su cabecera de 8
	// bytes) tiene que caber en el buffer. Los hijos ya se acotan contra su padre (tsf_riffchunk_read).
	if (!buffer || size < 0) return TSF_NULL;
	if (size >= 8)
	{
		const unsigned char* b = (const unsigned char*)buffer;
		tsf_u32 riffSize = (tsf_u32)b[4] | ((tsf_u32)b[5] << 8) | ((tsf_u32)b[6] << 16) | ((tsf_u32)b[7] << 24);
		if (riffSize > (tsf_u32)size - 8) return TSF_NULL;
	}
	f.buffer = (const char*)buffer;
	f.total = (unsigned int)size;
	stream.data = &f;
	return tsf_load(&stream);
}

enum { TSF_LOOPMODE_NONE, TSF_LOOPMODE_CONTINUOUS, TSF_LOOPMODE_SUSTAIN };

enum { TSF_SEGMENT_NONE, TSF_SEGMENT_DELAY, TSF_SEGMENT_ATTACK, TSF_SEGMENT_HOLD, TSF_SEGMENT_DECAY, TSF_SEGMENT_SUSTAIN, TSF_SEGMENT_RELEASE, TSF_SEGMENT_DONE };

struct tsf_hydra
{
	struct tsf_hydra_phdr *phdrs; struct tsf_hydra_pbag *pbags; struct tsf_hydra_pmod *pmods;
	struct tsf_hydra_pgen *pgens; struct tsf_hydra_inst *insts; struct tsf_hydra_ibag *ibags;
	struct tsf_hydra_imod *imods; struct tsf_hydra_igen *igens; struct tsf_hydra_shdr *shdrs;
	int phdrNum, pbagNum, pmodNum, pgenNum, instNum, ibagNum, imodNum, igenNum, shdrNum;
};

union tsf_hydra_genamount { struct { tsf_u8 lo, hi; } range; tsf_s16 shortAmount; tsf_u16 wordAmount; };
struct tsf_hydra_phdr { tsf_char20 presetName; tsf_u16 preset, bank, presetBagNdx; tsf_u32 library, genre, morphology; };
struct tsf_hydra_pbag { tsf_u16 genNdx, modNdx; };
struct tsf_hydra_pmod { tsf_u16 modSrcOper, modDestOper; tsf_s16 modAmount; tsf_u16 modAmtSrcOper, modTransOper; };
struct tsf_hydra_pgen { tsf_u16 genOper; union tsf_hydra_genamount genAmount; };
struct tsf_hydra_inst { tsf_char20 instName; tsf_u16 instBagNdx; };
struct tsf_hydra_ibag { tsf_u16 instGenNdx, instModNdx; };
struct tsf_hydra_imod { tsf_u16 modSrcOper, modDestOper; tsf_s16 modAmount; tsf_u16 modAmtSrcOper, modTransOper; };
struct tsf_hydra_igen { tsf_u16 genOper; union tsf_hydra_genamount genAmount; };
struct tsf_hydra_shdr { tsf_char20 sampleName; tsf_u32 start, end, startLoop, endLoop, sampleRate; tsf_u8 originalPitch; tsf_s8 pitchCorrection; tsf_u16 sampleLink, sampleType; };

// watermelon-audio (REQ-048 S4, D7): una lectura corta (archivo cortado, error de E/S) dejaba el registro
// con lo que hubiera en el heap y se daba por leido. Ahora devuelve 0 y la carga se rechaza.
// watermelon-audio (REQ-048 S4, D7): `read` devuelve lo que leyo; solo `size` es una lectura completa.
static int tsf_stream_read_exact(struct tsf_stream* stream, void* ptr, unsigned int size) { return (unsigned int)stream->read(stream->data, ptr, size) == size; }
#define TSFR(FIELD) if (!tsf_stream_read_exact(stream, &i->FIELD, sizeof(i->FIELD))) return 0;
static int tsf_hydra_read_phdr(struct tsf_hydra_phdr* i, struct tsf_stream* stream) { TSFR(presetName) TSFR(preset) TSFR(bank) TSFR(presetBagNdx) TSFR(library) TSFR(genre) TSFR(morphology) return 1; }
static int tsf_hydra_read_pbag(struct tsf_hydra_pbag* i, struct tsf_stream* stream) { TSFR(genNdx) TSFR(modNdx) return 1; }
static int tsf_hydra_read_pmod(struct tsf_hydra_pmod* i, struct tsf_stream* stream) { TSFR(modSrcOper) TSFR(modDestOper) TSFR(modAmount) TSFR(modAmtSrcOper) TSFR(modTransOper) return 1; }
static int tsf_hydra_read_pgen(struct tsf_hydra_pgen* i, struct tsf_stream* stream) { TSFR(genOper) TSFR(genAmount) return 1; }
static int tsf_hydra_read_inst(struct tsf_hydra_inst* i, struct tsf_stream* stream) { TSFR(instName) TSFR(instBagNdx) return 1; }
static int tsf_hydra_read_ibag(struct tsf_hydra_ibag* i, struct tsf_stream* stream) { TSFR(instGenNdx) TSFR(instModNdx) return 1; }
static int tsf_hydra_read_imod(struct tsf_hydra_imod* i, struct tsf_stream* stream) { TSFR(modSrcOper) TSFR(modDestOper) TSFR(modAmount) TSFR(modAmtSrcOper) TSFR(modTransOper) return 1; }
static int tsf_hydra_read_igen(struct tsf_hydra_igen* i, struct tsf_stream* stream) { TSFR(genOper) TSFR(genAmount) return 1; }
static int tsf_hydra_read_shdr(struct tsf_hydra_shdr* i, struct tsf_stream* stream) { TSFR(sampleName) TSFR(start) TSFR(end) TSFR(startLoop) TSFR(endLoop) TSFR(sampleRate) TSFR(originalPitch) TSFR(pitchCorrection) TSFR(sampleLink) TSFR(sampleType) return 1; }
#undef TSFR

// watermelon-audio (REQ-048 S2, 2.2c): `padPending` = el ultimo hijo leido de este chunk tenia largo
// impar y puede venir su byte de relleno (ver tsf_riffchunk_read).
struct tsf_riffchunk { tsf_fourcc id; tsf_u32 size; tsf_u8 padPending; };
struct tsf_envelope { float delay, attack, hold, decay, sustain, release, keynumToHold, keynumToDecay; };
struct tsf_voice_envelope { unsigned char segment, segmentIsExponential : 1, isAmpEnv : 1; short midiVelocity; float level, slope; int samplesUntilNextSegment; struct tsf_envelope parameters; };
// watermelon-audio (REQ-041 S1): `gain` es el termino de nivel de la voz que el filtro aporta,
// 1/sqrt(q) (SF2 p. 59), y va DENTRO de los coeficientes del numerador (a0/a1 aca; b en la
// forma de FluidSynth, fluid_iir_filter_impl.cpp:86-101), no en noteGainDB: asi lo llevan las
// dos escrituras del Q y el bloque dinamico por igual, y `dynamicGain` no lo ve.
struct tsf_voice_lowpass { double QInv, gain, a0, a1, b1, b2, z1, z2; TSF_BOOL active; };
struct tsf_voice_lfo { int samplesUntil; float level, delta; };

struct tsf_region
{
	int loop_mode;
	unsigned int sample_rate;
	unsigned char lokey, hikey, lovel, hivel;
	unsigned int group, offset, end, loop_start, loop_end;
	int transpose, tune, pitch_keycenter, pitch_keytrack;
	float attenuation, pan;
	// watermelon-audio (REQ-040): reverbEffectsSend (16) y chorusEffectsSend (15), en 0..1.
	// tsf los declaraba "NOT YET IMPLEMENTED"; sobre GeneralUser 11 117 de 12 311 zonas
	// declaran reverb y 4390 chorus. Los consume tsf_voice_render en los dos buses de sends.
	float reverbSend, chorusSend;
	struct tsf_envelope ampenv, modenv;
	int initialFilterQ, initialFilterFc;
	int modEnvToPitch, modEnvToFilterFc, modLfoToFilterFc, modLfoToVolume;
	float delayModLFO;
	int freqModLFO, modLfoToPitch;
	float delayVibLFO;
	int freqVibLFO, vibLfoToPitch;
};

struct tsf_preset
{
	tsf_char20 presetName;
	tsf_u16 preset, bank;
	struct tsf_region* regions;
	int regionNum;
	// watermelon-audio (MINI-063, D2): lokey, hikey, lovel, hivel de cada region, 4 B por region (el indice i es la region i).
	// El note-on busca aca y solo toca el `tsf_region` de las que calzan. Lo comparte `tsf_copy` junto con `regions`.
	unsigned char* ranges;
};

struct tsf_voice
{
	int playingPreset, playingKey, playingChannel, heldSustain;
	struct tsf_region* region;
	double pitchInputTimecents, pitchOutputFactor;
	double sourceSamplePosition;
	float  noteGainDB, panFactorLeft, panFactorRight;
	unsigned int playIndex, loopStart, loopEnd;
	struct tsf_voice_envelope ampenv, modenv;
	struct tsf_voice_lowpass lowpass;
	struct tsf_voice_lfo modlfo, viblfo;
	// watermelon-audio (MINI-027): el corte del filtro y cuanto mod env entra a el son POR VOZ.
	// Hasta aca tsf_voice_render los leia de `region->` en cada bloque cuando la region tenia
	// envolvente o LFO al filtro (`dynamicLowpass`), y pisaba en el primer bloque lo que un
	// modulador de velocity -> initialFilterFc (SF2 §8.4, defaults #2) habia escrito en la voz:
	// medido sobre GeneralUser, 166 zonas de instrumento en 24 instrumentos (cellos, strings,
	// bronces, hi-hats, crashes) con el velocity -> filtro INERTE. Se copian de la region en
	// tsf_note_on; tsf_ext los reemplaza por los modulados.
	float initialFilterFc, modEnvToFilterFc;
	// watermelon-audio (REQ-040 S3): los sends POR VOZ. Arrancan como los de la region
	// (gens 16/15 sumados) y tsf_ext les suma lo que los moduladores resuelven al disparar
	// (default #8/#9: CC91/CC93 en su valor de reset). El render lee estos, no la region.
	float reverbSend, chorusSend;
};

struct tsf_channel
{
	unsigned short presetIndex, bank, pitchWheel, midiPan, midiVolume, midiExpression, midiRPN, midiData : 14, sustain : 1;
	float panOffset, gainDB, pitchRange, tuning;
};

struct tsf_channels
{
	void (*setupVoice)(tsf* f, struct tsf_voice* voice);
	int channelNum, activeChannel;
	struct tsf_channel channels[1];
};

static double tsf_timecents2Secsd(double timecents) { return TSF_POW(2.0, timecents / 1200.0); }
static float tsf_timecents2Secsf(float timecents) { return TSF_POWF(2.0f, timecents / 1200.0f); }
// watermelon-audio (MINI-026): rango completo de la envolvente de volumen, en ln de ganancia.
// 100 dB = SF2 §8.1.2 #36/#38; ln(10^(-100/20)) = -5 ln 10 = -11.512925.
#define TSF_ENVELOPE_FULL_RANGE_LN (-11.512925f)
static float tsf_cents2Hertz(float cents) { return 8.176f * TSF_POWF(2.0f, cents / 1200.0f); }
static float tsf_decibelsToGain(float db) { return (db > -100.f ? TSF_POWF(10.0f, db * 0.05f) : 0); }
static float tsf_gainToDecibels(float gain) { return (gain <= .00001f ? -100.f : (float)(20.0 * TSF_LOG10(gain))); }

// watermelon-audio (REQ-048 S2, tarea 2.2c): RIFF rellena con un byte en cero un chunk de largo
// impar; el largo del chunk no lo cuenta y el del padre si. tsf no lo saltaba: tras un chunk impar
// el encabezado siguiente se leia corrido un byte, se daba por invalido y la carga terminaba sin
// `pdta`. Un .sf3 LEGITIMO cuya muestra Ogg mide un numero impar de bytes se rechazaba (hallazgo de
// MINI-038; medido en REQ-048 S1: es la paridad, no stb_vorbis). El relleno se consume al leer el
// hermano siguiente, mirando ese byte: si es 0 es el relleno, y si no es el primer byte del id que
// sigue (ningun id valido empieza en 0, ver abajo), porque hay escritores que no rellenan y tsf hoy
// los carga. Si el padre ya no tiene bytes, no hay relleno que leer.
static TSF_BOOL tsf_riffchunk_read(struct tsf_riffchunk* parent, struct tsf_riffchunk* chunk, struct tsf_stream* stream)
{
	TSF_BOOL IsRiff, IsList;
	unsigned int idRead = 0;
	// watermelon-audio (REQ-048 S4, D7): todas las lecturas de este lector son exactas (tsf_stream_read_exact): una
	// lectura corta dejaba id/size a medio llenar y se tomaba por un chunk.
	chunk->padPending = 0;
	if (parent && parent->padPending && parent->size > 0)
	{
		if (!tsf_stream_read_exact(stream, &chunk->id[0], 1)) return TSF_FALSE;
		if (chunk->id[0] == 0) parent->size--; // el relleno
		else idRead = 1;                         // escritor sin relleno: es el id del hermano
	}
	if (parent) parent->padPending = 0;
	if (parent && sizeof(tsf_fourcc) + sizeof(tsf_u32) > parent->size) return TSF_FALSE;
	if (!tsf_stream_read_exact(stream, &chunk->id[idRead], sizeof(tsf_fourcc) - idRead) || *chunk->id <= ' ' || *chunk->id >= 'z') return TSF_FALSE;
	if (!tsf_stream_read_exact(stream, &chunk->size, sizeof(tsf_u32))) return TSF_FALSE;
	// watermelon-audio (REQ-048 S5): `8 + chunk->size` en size_t daba la vuelta en 32 bits (armeabi-v7a, x86) con un largo de
	// 0xFFFFFFF8..0xFFFFFFFF y el hijo "cabia"; el padre ya tiene >= 8 (arriba), asi que se compara contra lo que le queda tras la
	// cabecera y se descuentan por separado, sin sumar antes. El mismo font se comportaba distinto segun la ABI.
	if (parent && chunk->size > parent->size - (tsf_u32)(sizeof(tsf_fourcc) + sizeof(tsf_u32))) return TSF_FALSE;
	if (parent) parent->size -= (tsf_u32)(sizeof(tsf_fourcc) + sizeof(tsf_u32)), parent->size -= chunk->size, parent->padPending = (tsf_u8)(chunk->size & 1);
	IsRiff = TSF_FourCCEquals(chunk->id, "RIFF"), IsList = TSF_FourCCEquals(chunk->id, "LIST");
	if (IsRiff && parent) return TSF_FALSE; //not allowed
	if (!IsRiff && !IsList) return TSF_TRUE; //custom type without sub type
	// watermelon-audio (REQ-048 S4, D7): un RIFF/LIST de menos de 4 bytes no tiene ni su tipo; restarlo daba la vuelta
	// (~0xFFFFFFFC) y los hijos se acotaban contra ese largo, asi que cada reserva seguia lo que declaraba el hijo.
	if (chunk->size < sizeof(tsf_fourcc)) return TSF_FALSE;
	if (!tsf_stream_read_exact(stream, &chunk->id, sizeof(tsf_fourcc)) || *chunk->id <= ' ' || *chunk->id >= 'z') return TSF_FALSE;
	chunk->size -= sizeof(tsf_fourcc);
	return TSF_TRUE;
}

static void tsf_region_clear(struct tsf_region* i, TSF_BOOL for_relative)
{
	TSF_MEMSET(i, 0, sizeof(struct tsf_region));
	i->hikey = i->hivel = 127;
	i->pitch_keycenter = 60; // C4
	if (for_relative) return;

	i->pitch_keytrack = 100;

	i->pitch_keycenter = -1;

	// SF2 defaults in timecents.
	i->ampenv.delay = i->ampenv.attack = i->ampenv.hold = i->ampenv.decay = i->ampenv.release = -12000.0f;
	i->modenv.delay = i->modenv.attack = i->modenv.hold = i->modenv.decay = i->modenv.release = -12000.0f;

	i->initialFilterFc = 13500;

	i->delayModLFO = -12000.0f;
	i->delayVibLFO = -12000.0f;
}

static void tsf_region_operator(struct tsf_region* region, tsf_u16 genOper, union tsf_hydra_genamount* amount, struct tsf_region* merge_region)
{
	enum
	{
		_GEN_TYPE_MASK       = 0x0F,
		GEN_FLOAT            = 0x01,
		GEN_INT              = 0x02,
		GEN_UINT_ADD         = 0x03,
		GEN_UINT_ADD15       = 0x04,
		GEN_KEYRANGE         = 0x05,
		GEN_VELRANGE         = 0x06,
		GEN_LOOPMODE         = 0x07,
		GEN_GROUP            = 0x08,
		GEN_KEYCENTER        = 0x09,

		_GEN_LIMIT_MASK      = 0xF0,
		GEN_INT_LIMIT12K     = 0x10, //min -12000, max 12000
		GEN_INT_LIMITFC      = 0x20, //min 1500, max 13500
		GEN_INT_LIMITQ       = 0x30, //min 0, max 960
		GEN_INT_LIMIT960     = 0x40, //min -960, max 960
		GEN_INT_LIMIT16K4500 = 0x50, //min -16000, max 4500
		GEN_FLOAT_LIMIT12K5K = 0x60, //min -12000, max 5000
		GEN_FLOAT_LIMIT12K8K = 0x70, //min -12000, max 8000
		GEN_FLOAT_LIMIT1200  = 0x80, //min -1200, max 1200
		GEN_FLOAT_LIMITPAN   = 0x90, //* .001f, min -.5f, max .5f,
		GEN_FLOAT_LIMITATTN  = 0xA0, //* .1f, min 0, max 144.0
		GEN_FLOAT_MAX1000    = 0xB0, //min 0, max 1000
		GEN_FLOAT_MAX1440    = 0xC0, //min 0, max 1440
		// watermelon-audio (REQ-040): los sends de efectos, gens 15/16, en 0.1 % -> 0..1.
		GEN_FLOAT_LIMITSEND  = 0xD0, //* .001f, min 0, max 1

		_GEN_MAX = 59
	};
	#define _TSFREGIONOFFSET(TYPE, FIELD) (unsigned char)(((TYPE*)&((struct tsf_region*)0)->FIELD) - (TYPE*)0)
	#define _TSFREGIONENVOFFSET(TYPE, ENV, FIELD) (unsigned char)(((TYPE*)&((&(((struct tsf_region*)0)->ENV))->FIELD)) - (TYPE*)0)
	static const struct { unsigned char mode, offset; } genMetas[_GEN_MAX] =
	{
		{ GEN_UINT_ADD                     , _TSFREGIONOFFSET(unsigned int, offset               ) }, // 0 StartAddrsOffset
		{ GEN_UINT_ADD                     , _TSFREGIONOFFSET(unsigned int, end                  ) }, // 1 EndAddrsOffset
		{ GEN_UINT_ADD                     , _TSFREGIONOFFSET(unsigned int, loop_start           ) }, // 2 StartloopAddrsOffset
		{ GEN_UINT_ADD                     , _TSFREGIONOFFSET(unsigned int, loop_end             ) }, // 3 EndloopAddrsOffset
		{ GEN_UINT_ADD15                   , _TSFREGIONOFFSET(unsigned int, offset               ) }, // 4 StartAddrsCoarseOffset
		{ GEN_INT   | GEN_INT_LIMIT12K     , _TSFREGIONOFFSET(         int, modLfoToPitch        ) }, // 5 ModLfoToPitch
		{ GEN_INT   | GEN_INT_LIMIT12K     , _TSFREGIONOFFSET(         int, vibLfoToPitch        ) }, // 6 VibLfoToPitch
		{ GEN_INT   | GEN_INT_LIMIT12K     , _TSFREGIONOFFSET(         int, modEnvToPitch        ) }, // 7 ModEnvToPitch
		{ GEN_INT   | GEN_INT_LIMITFC      , _TSFREGIONOFFSET(         int, initialFilterFc      ) }, // 8 InitialFilterFc
		{ GEN_INT   | GEN_INT_LIMITQ       , _TSFREGIONOFFSET(         int, initialFilterQ       ) }, // 9 InitialFilterQ
		{ GEN_INT   | GEN_INT_LIMIT12K     , _TSFREGIONOFFSET(         int, modLfoToFilterFc     ) }, //10 ModLfoToFilterFc
		{ GEN_INT   | GEN_INT_LIMIT12K     , _TSFREGIONOFFSET(         int, modEnvToFilterFc     ) }, //11 ModEnvToFilterFc
		{ GEN_UINT_ADD15                   , _TSFREGIONOFFSET(unsigned int, end                  ) }, //12 EndAddrsCoarseOffset
		{ GEN_INT   | GEN_INT_LIMIT960     , _TSFREGIONOFFSET(         int, modLfoToVolume       ) }, //13 ModLfoToVolume
		{ 0                                , (0                                                  ) }, //   Unused
		// watermelon-audio (REQ-040): los dos sends SUMAN preset + instrumento como todo GEN_FLOAT.
		{ GEN_FLOAT | GEN_FLOAT_LIMITSEND  , _TSFREGIONOFFSET(       float, chorusSend           ) }, //15 ChorusEffectsSend
		{ GEN_FLOAT | GEN_FLOAT_LIMITSEND  , _TSFREGIONOFFSET(       float, reverbSend           ) }, //16 ReverbEffectsSend
		{ GEN_FLOAT | GEN_FLOAT_LIMITPAN   , _TSFREGIONOFFSET(       float, pan                  ) }, //17 Pan
		{ 0                                , (0                                                  ) }, //   Unused
		{ 0                                , (0                                                  ) }, //   Unused
		{ 0                                , (0                                                  ) }, //   Unused
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K5K , _TSFREGIONOFFSET(       float, delayModLFO          ) }, //21 DelayModLFO
		{ GEN_INT   | GEN_INT_LIMIT16K4500 , _TSFREGIONOFFSET(         int, freqModLFO           ) }, //22 FreqModLFO
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K5K , _TSFREGIONOFFSET(       float, delayVibLFO          ) }, //23 DelayVibLFO
		{ GEN_INT   | GEN_INT_LIMIT16K4500 , _TSFREGIONOFFSET(         int, freqVibLFO           ) }, //24 FreqVibLFO
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K5K , _TSFREGIONENVOFFSET(    float, modenv, delay        ) }, //25 DelayModEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K8K , _TSFREGIONENVOFFSET(    float, modenv, attack       ) }, //26 AttackModEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K5K , _TSFREGIONENVOFFSET(    float, modenv, hold         ) }, //27 HoldModEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K8K , _TSFREGIONENVOFFSET(    float, modenv, decay        ) }, //28 DecayModEnv
		{ GEN_FLOAT | GEN_FLOAT_MAX1000    , _TSFREGIONENVOFFSET(    float, modenv, sustain      ) }, //29 SustainModEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K8K , _TSFREGIONENVOFFSET(    float, modenv, release      ) }, //30 ReleaseModEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT1200  , _TSFREGIONENVOFFSET(    float, modenv, keynumToHold ) }, //31 KeynumToModEnvHold
		{ GEN_FLOAT | GEN_FLOAT_LIMIT1200  , _TSFREGIONENVOFFSET(    float, modenv, keynumToDecay) }, //32 KeynumToModEnvDecay
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K5K , _TSFREGIONENVOFFSET(    float, ampenv, delay        ) }, //33 DelayVolEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K8K , _TSFREGIONENVOFFSET(    float, ampenv, attack       ) }, //34 AttackVolEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K5K , _TSFREGIONENVOFFSET(    float, ampenv, hold         ) }, //35 HoldVolEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K8K , _TSFREGIONENVOFFSET(    float, ampenv, decay        ) }, //36 DecayVolEnv
		{ GEN_FLOAT | GEN_FLOAT_MAX1440    , _TSFREGIONENVOFFSET(    float, ampenv, sustain      ) }, //37 SustainVolEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT12K8K , _TSFREGIONENVOFFSET(    float, ampenv, release      ) }, //38 ReleaseVolEnv
		{ GEN_FLOAT | GEN_FLOAT_LIMIT1200  , _TSFREGIONENVOFFSET(    float, ampenv, keynumToHold ) }, //39 KeynumToVolEnvHold
		{ GEN_FLOAT | GEN_FLOAT_LIMIT1200  , _TSFREGIONENVOFFSET(    float, ampenv, keynumToDecay) }, //40 KeynumToVolEnvDecay
		{ 0                                , (0                                                  ) }, //   Instrument (special)
		{ 0                                , (0                                                  ) }, //   Reserved
		{ GEN_KEYRANGE                     , (0                                                  ) }, //43 KeyRange
		{ GEN_VELRANGE                     , (0                                                  ) }, //44 VelRange
		{ GEN_UINT_ADD15                   , _TSFREGIONOFFSET(unsigned int, loop_start           ) }, //45 StartloopAddrsCoarseOffset
		{ 0                                , (0                                                  ) }, //46 Keynum (special)
		{ 0                                , (0                                                  ) }, //47 Velocity (special)
		{ GEN_FLOAT | GEN_FLOAT_LIMITATTN  , _TSFREGIONOFFSET(       float, attenuation          ) }, //48 InitialAttenuation
		{ 0                                , (0                                                  ) }, //   Reserved
		{ GEN_UINT_ADD15                   , _TSFREGIONOFFSET(unsigned int, loop_end             ) }, //50 EndloopAddrsCoarseOffset
		{ GEN_INT                          , _TSFREGIONOFFSET(         int, transpose            ) }, //51 CoarseTune
		{ GEN_INT                          , _TSFREGIONOFFSET(         int, tune                 ) }, //52 FineTune
		{ 0                                , (0                                                  ) }, //   SampleID (special)
		{ GEN_LOOPMODE                     , _TSFREGIONOFFSET(         int, loop_mode            ) }, //54 SampleModes
		{ 0                                , (0                                                  ) }, //   Reserved
		{ GEN_INT                          , _TSFREGIONOFFSET(         int, pitch_keytrack       ) }, //56 ScaleTuning
		{ GEN_GROUP                        , _TSFREGIONOFFSET(unsigned int, group                ) }, //57 ExclusiveClass
		{ GEN_KEYCENTER                    , _TSFREGIONOFFSET(         int, pitch_keycenter      ) }, //58 OverridingRootKey
	};
	#undef _TSFREGIONOFFSET
	#undef _TSFREGIONENVOFFSET
	if (amount)
	{
		int offset;
		if (genOper >= _GEN_MAX) return;
		offset = genMetas[genOper].offset;
		switch (genMetas[genOper].mode & _GEN_TYPE_MASK)
		{
			case GEN_FLOAT:      ((       float*)region)[offset]  = amount->shortAmount;     return;
			case GEN_INT:        ((         int*)region)[offset]  = amount->shortAmount;     return;
			case GEN_UINT_ADD:   ((unsigned int*)region)[offset] += amount->shortAmount;     return;
			case GEN_UINT_ADD15: ((unsigned int*)region)[offset] += amount->shortAmount<<15; return;
			case GEN_KEYRANGE:   region->lokey = amount->range.lo; region->hikey = amount->range.hi; return;
			case GEN_VELRANGE:   region->lovel = amount->range.lo; region->hivel = amount->range.hi; return;
			case GEN_LOOPMODE:   region->loop_mode       = ((amount->wordAmount&3) == 3 ? TSF_LOOPMODE_SUSTAIN : ((amount->wordAmount&3) == 1 ? TSF_LOOPMODE_CONTINUOUS : TSF_LOOPMODE_NONE)); return;
			case GEN_GROUP:      region->group           = amount->wordAmount;  return;
			case GEN_KEYCENTER:  region->pitch_keycenter = amount->shortAmount; return;
		}
	}
	else //merge regions and clamp values
	{
		for (genOper = 0; genOper != _GEN_MAX; genOper++)
		{
			int offset = genMetas[genOper].offset;
			switch (genMetas[genOper].mode & _GEN_TYPE_MASK)
			{
				case GEN_FLOAT:
				{
					float *val = &((float*)region)[offset], vfactor, vmin, vmax;
					*val += ((float*)merge_region)[offset];
					switch (genMetas[genOper].mode & _GEN_LIMIT_MASK)
					{
						case GEN_FLOAT_LIMIT12K5K: vfactor =   1.0f; vmin = -12000.0f; vmax = 5000.0f; break;
						case GEN_FLOAT_LIMIT12K8K: vfactor =   1.0f; vmin = -12000.0f; vmax = 8000.0f; break;
						case GEN_FLOAT_LIMIT1200:  vfactor =   1.0f; vmin =  -1200.0f; vmax = 1200.0f; break;
						case GEN_FLOAT_LIMITPAN:   vfactor = 0.001f; vmin =     -0.5f; vmax =    0.5f; break;
						// watermelon-audio (MINI-024): 0.4 dB por dB declarado, no 0.1. Es la
						// peculiaridad del hardware que el SoundFont-Spec-Test pide emular "for
						// compatibility with existing SoundFonts" y que FluidSynth aplica (prueba #11:
						// -2.00 dB por paso de 5 dB). Con 0.01/cB, todo preset con atenuacion
						// declarada sonaba mas fuerte de lo programado y sus capas a 20 dB quedaban a
						// 5. El factor es SOLO del generador: los moduladores a initialAttenuation
						// (default #1 y los del archivo) entran en dB sin factor (prueba #13 A: 2.34 dB
						// de 127 -> 111, exactamente el spec). El tope de 1440 cB pasa de 14.4 a 57.6.
						case GEN_FLOAT_LIMITATTN:  vfactor =  0.04f; vmin =      0.0f; vmax =   57.6f; break;
						case GEN_FLOAT_MAX1000:    vfactor =   1.0f; vmin =      0.0f; vmax = 1000.0f; break;
						case GEN_FLOAT_MAX1440:    vfactor =   1.0f; vmin =      0.0f; vmax = 1440.0f; break;
						case GEN_FLOAT_LIMITSEND:  vfactor = 0.001f; vmin =      0.0f; vmax =    1.0f; break;
						default: continue;
					}
					*val *= vfactor;
					if      (*val < vmin) *val = vmin;
					else if (*val > vmax) *val = vmax;
					continue;
				}
				case GEN_INT:
				{
					int *val = &((int*)region)[offset], vmin, vmax;
					*val += ((int*)merge_region)[offset];
					switch (genMetas[genOper].mode & _GEN_LIMIT_MASK)
					{
						case GEN_INT_LIMIT12K:     vmin = -12000; vmax = 12000; break;
						case GEN_INT_LIMITFC:      vmin =   1500; vmax = 13500; break;
						case GEN_INT_LIMITQ:       vmin =      0; vmax =   960; break;
						case GEN_INT_LIMIT960:     vmin =   -960; vmax =   960; break;
						case GEN_INT_LIMIT16K4500: vmin = -16000; vmax =  4500; break;
						default: continue;
					}
					if      (*val < vmin) *val = vmin;
					else if (*val > vmax) *val = vmax;
					continue;
				}
				case GEN_UINT_ADD:
				{
					((unsigned int*)region)[offset] += ((unsigned int*)merge_region)[offset];
					continue;
				}
			}
		}
	}
}

static void tsf_region_envtosecs(struct tsf_envelope* p, TSF_BOOL sustainIsGain)
{
	// EG times need to be converted from timecents to seconds.
	// Pin very short EG segments.  Timecents don't get to zero, and our EG is
	// happier with zero values.
	p->delay   = (p->delay   < -11950.0f ? 0.0f : tsf_timecents2Secsf(p->delay));
	p->attack  = (p->attack  < -11950.0f ? 0.0f : tsf_timecents2Secsf(p->attack));
	p->release = (p->release < -11950.0f ? 0.0f : tsf_timecents2Secsf(p->release));

	// If we have dynamic hold or decay times depending on key number we need
	// to keep the values in timecents so we can calculate it during startNote
	if (!p->keynumToHold)  p->hold  = (p->hold  < -11950.0f ? 0.0f : tsf_timecents2Secsf(p->hold));
	if (!p->keynumToDecay) p->decay = (p->decay < -11950.0f ? 0.0f : tsf_timecents2Secsf(p->decay));

	if (p->sustain < 0.0f) p->sustain = 0.0f;
	else if (sustainIsGain) p->sustain = tsf_decibelsToGain(-p->sustain / 10.0f);
	else p->sustain = 1.0f - (p->sustain / 1000.0f);
}

// watermelon-audio (REQ-048 S5, D12): el presupuesto de la carga. UN contador (bytes vivos por categoria, visitas) por el que
// pasa TODA reserva que depende del contenido del font (`tsf_budget_malloc` / `tsf_budget_realloc`): chequea ANTES de pedir el
// limite de su categoria y el techo T, sin desborde (comparaciones `a > lim - b`, en 64 bits aunque size_t sea de 32). Un
// TSF_MALLOC / TSF_REALLOC en el camino de carga fuera de estos dos lo rechaza `scripts/check-tsf-load-alloc.py`. Lo que se
// libera no se descuenta: el presupuesto muere con `tsf_load` y un TSF_FREE no puede abrir margen que una reserva use despues.
#define TSF_VORBIS_BUFFER_SIZE (1024 * 1024)
#define TSF_LOAD_CEILING_DEFAULT ((tsf_u64)640 * 1024 * 1024)
#ifndef TSF_LOAD_CEILING
#  define TSF_LOAD_CEILING() TSF_LOAD_CEILING_DEFAULT
#endif
#define TSF_LOAD_REGION_BYTES_FLOOR ((tsf_u64)16 * 1024 * 1024)
#define TSF_LOAD_VISITS_FLOOR ((tsf_u64)1000000)
#define TSF_LOAD_VISITS_PER_RECORD 64
#define TSF_LOAD_FLOATS_PER_SMPL_BYTE 64
#define TSF_LOAD_OGG_OPEN_PER_SMPL_BYTE 4
#ifndef TSF_LOAD_OGG_OPEN_FACTOR
#  define TSF_LOAD_OGG_OPEN_FACTOR() ((tsf_u64)TSF_LOAD_OGG_OPEN_PER_SMPL_BYTE) // la sonda de los tests lo sobreescribe
#endif
#ifndef TSF_ORDER_STEP
#  define TSF_ORDER_STEP() ((void)0) // sonda de los tests: un paso del orden de los presets (REQ-048 S5, D14)
#endif
#ifndef TSF_NOTE_ON_STEP
#  define TSF_NOTE_ON_STEP(kind) ((void)0) // sonda de los tests (MINI-063, D4): kind 0 = una region cuyo `tsf_region` se toca, 1 = una voz recorrida
#endif

enum { TSF_BUDGET_HYDRA, TSF_BUDGET_RAW, TSF_BUDGET_FLOATS, TSF_BUDGET_STB, TSF_BUDGET_PRESETS, TSF_BUDGET_REGIONS, TSF_BUDGET_STRUCT, TSF_BUDGET_SCRATCH, TSF_BUDGET_CATEGORIES };

struct tsf_load_budget
{
	tsf_u64 live[TSF_BUDGET_CATEGORIES];  // bytes vivos por categoria
	tsf_u64 limit[TSF_BUDGET_CATEGORIES];
	tsf_u64 total, peak, ceiling;         // vivos de todas las categorias, el maximo que alcanzaron, y T
	tsf_u64 floatLimit;                   // floats producidos <= 64 x bytes del chunk `smpl`
	tsf_u64 oggOpened, oggLimit;          // D15: suma de los bytes de los rangos Ogg abiertos <= 4 x bytes del chunk `smpl`
	tsf_u64 visits, visitLimit;           // visitas de la pasada de conteo de regiones
};

static void tsf_budget_init(struct tsf_load_budget* b, tsf_u64 riffSize)
{
	int i;
	TSF_MEMSET(b, 0, sizeof(*b));
	b->ceiling = TSF_LOAD_CEILING();
	for (i = 0; i != TSF_BUDGET_CATEGORIES; i++) b->limit[i] = b->ceiling;
	b->limit[TSF_BUDGET_STB] = TSF_VORBIS_BUFFER_SIZE;
	// D8: bytes de regiones <= max(16 MiB, el archivo). `riffSize` es el `chunkHead.size` de `tsf_load`: ya descuenta el tipo «sfbk» (4)
	// y no cuenta «RIFF» ni el largo (8), asi que el archivo mide `riffSize + 12`.
	b->limit[TSF_BUDGET_REGIONS] = (riffSize + 12 > TSF_LOAD_REGION_BYTES_FLOOR ? riffSize + 12 : TSF_LOAD_REGION_BYTES_FLOOR);
	b->visitLimit = TSF_LOAD_VISITS_FLOOR;
}

// D2: los floats que la carga puede producir, segun los bytes del chunk de muestras. +1 de la muestra de guarda en el limite de bytes.
// D15: y los bytes de Ogg que puede abrir, segun los mismos bytes.
static void tsf_budget_set_float_limit(struct tsf_load_budget* b, tsf_u64 smplBytes)
{
	b->floatLimit = smplBytes * TSF_LOAD_FLOATS_PER_SMPL_BYTE;
	if (b->floatLimit > 0x7FFFFFFFULL) b->floatLimit = 0x7FFFFFFFULL; // `resNum` es de 32 bits
	b->limit[TSF_BUDGET_FLOATS] = (b->floatLimit + 1) * sizeof(float);
	b->oggLimit = smplBytes * TSF_LOAD_OGG_OPEN_FACTOR(); // en 64 bits: smplBytes < 2^32
}

// D15: cobra los `bytes` de un rango Ogg ANTES de abrirlo. Un Ogg de solo encabezados (sin audio) bajo N `shdr` abre N decoders completos
// sin producir un float, asi que ni el limite de floats ni el de memoria lo ven: lo acota lo que se abre. 0 (sin cobrar) si no cabe.
static int tsf_budget_charge_ogg_open(struct tsf_load_budget* b, tsf_u64 bytes)
{
	if (b->oggOpened > b->oggLimit || bytes > b->oggLimit - b->oggOpened) return 0;
	b->oggOpened += bytes;
	return 1;
}

// 1 si una reserva de `newBytes` que reemplaza a `oldBytes` (0 si no hay) cabe en el limite de su categoria y en T.
static int tsf_budget_admit(const struct tsf_load_budget* b, int cat, tsf_u64 oldBytes, tsf_u64 newBytes)
{
	tsf_u64 catLive, totalLive;
	if (newBytes <= oldBytes) return 1; // no crece
	if (newBytes > (tsf_u64)(size_t)~(size_t)0) return 0; // no cabe en un size_t (32 bits)
	catLive = b->live[cat] - oldBytes; totalLive = b->total - oldBytes;
	if (catLive > b->limit[cat] || newBytes > b->limit[cat] - catLive) return 0;
	if (totalLive > b->ceiling || newBytes > b->ceiling - totalLive) return 0;
	return 1;
}

static void tsf_budget_account(struct tsf_load_budget* b, int cat, tsf_u64 oldBytes, tsf_u64 newBytes)
{
	b->live[cat] = b->live[cat] - oldBytes + newBytes;
	b->total = b->total - oldBytes + newBytes;
	if (b->total > b->peak) b->peak = b->total;
}

// El envoltorio: devuelve NULL (sin pedir nada) si no cabe, y NULL si TSF_MALLOC falla.
static void* tsf_budget_malloc(struct tsf_load_budget* b, int cat, tsf_u64 bytes)
{
	void* p;
	if (!tsf_budget_admit(b, cat, 0, bytes)) return TSF_NULL;
	p = TSF_MALLOC((size_t)bytes);
	if (p) tsf_budget_account(b, cat, 0, bytes);
	return p;
}

// Como realloc: NULL si no cabe o falla, y `ptr` sigue siendo del llamador. Un realloc cuenta como reemplazo.
static void* tsf_budget_realloc(struct tsf_load_budget* b, int cat, void* ptr, tsf_u64 oldBytes, tsf_u64 newBytes)
{
	void* p;
	if (ptr && newBytes == oldBytes) return ptr;
	if (!tsf_budget_admit(b, cat, oldBytes, newBytes)) return TSF_NULL;
	p = TSF_REALLOC(ptr, (size_t)newBytes);
	if (p) tsf_budget_account(b, cat, oldBytes, newBytes);
	return p;
}

// D3: hace crecer el buffer de floats hasta cubrir `need`. Crece como siempre (se duplica hasta 1 Mi floats por paso), pero ACOTADO
// al presupuesto: si el paso pasaria el limite crece solo hasta el limite, y rechaza recien si `need` lo pasa. `*pRes` sigue
// siendo del llamador si falla.
static int tsf_budget_grow_floats(struct tsf_load_budget* b, float** pRes, tsf_u32* pResMax, tsf_u64 need, tsf_u32 initial)
{
	tsf_u64 newMax = *pResMax; float* grown;
	if (need > b->floatLimit) return 0;
	do { newMax += (newMax ? (newMax < 1048576 ? newMax : 1048576) : initial); } while (need > newMax);
	if (newMax > b->floatLimit) newMax = b->floatLimit;
	// Y a lo que queda de T para esta categoria: un `need` que cabe no se rechaza porque el paso doblado no cabe. Si ni `need` cabe
	// el realloc de abajo lo rechaza (admite contra T y contra el limite de la categoria).
	{
		const tsf_u64 others = b->total - b->live[TSF_BUDGET_FLOATS];
		const tsf_u64 room = (others < b->ceiling ? (b->ceiling - others) / sizeof(float) : 0);
		if (newMax > room) newMax = (room > need ? room : need);
	}
	grown = (float*)tsf_budget_realloc(b, TSF_BUDGET_FLOATS, *pRes, b->live[TSF_BUDGET_FLOATS], newMax * sizeof(float));
	if (!grown) return 0;
	*pRes = grown; *pResMax = (tsf_u32)newMax;
	return 1;
}

// Deja el buffer en `count` floats mas la muestra de guarda (D5): si el realloc falla sigue el buffer grande.
static void tsf_budget_trim_floats(struct tsf_load_budget* b, float** pBuf, tsf_u64 count)
{
	const tsf_u64 want = (count + 1) * sizeof(float);
	float* t;
	if (b->live[TSF_BUDGET_FLOATS] == want) return;
	t = (float*)tsf_budget_realloc(b, TSF_BUDGET_FLOATS, *pBuf, b->live[TSF_BUDGET_FLOATS], want);
	if (t) *pBuf = t;
}


// watermelon-audio (REQ-048 S2, AC-048.3; F9/F10 de S0, TinySoundFont #123). `tsf_load_presets`
// recorre phdr -> pbag -> pgen -> inst -> ibag -> igen -> shdr con indices del archivo: cierra
// cada rango con el registro i+1 (de phdr, pbag, inst e ibag), itera con `!=` (un rango que
// retrocede no termina) y no acotaba ninguno contra su tabla. Un font hostil leia fuera del heap
// (HBO, BUS y, si el indice caia en lo que stb ya habia liberado, UAF). Se valida ANTES de
// recorrer, y solo lo que el recorrido alcanza: cada tabla hasta el registro que cierra la ultima
// zona de su padre. Lo que esta fuera de ese tramo nunca se lee y no rechaza el font.
// Un indice fuera de rango devuelve NULL, como un RIFF roto. Los instrumentos fuera de rango NO
// rechazan: `tsf_load_presets` ya los salteaba y el lector de moduladores (que replica su
// recorrido) tambien; ver alli el limite, que ahora excluye al terminal EOI.
static int tsf_hydra_valid(const struct tsf_hydra* hydra)
{
	enum { GenSampleID = 53 };
	int i, pbagEnd, pgenEnd, ibagEnd, igenEnd;

	// Los terminales EOP y EOI se leen abajo (SF2 7.2 y 7.6). Con las demas tablas vacias, el tope
	// de cada tramo (`pbagEnd >= pbagNum`, ...) ya rechaza o no hay nada que leer.
	if (hydra->phdrNum < 1 || hydra->instNum < 1) return 0;

	// phdr -> pbag: cada preset es [presetBagNdx(i), presetBagNdx(i+1)), y el terminal EOP lo cierra.
	for (i = 0; i + 1 < hydra->phdrNum; i++) if (hydra->phdrs[i].presetBagNdx > hydra->phdrs[i + 1].presetBagNdx) return 0;
	pbagEnd = hydra->phdrs[hydra->phdrNum - 1].presetBagNdx;
	if (pbagEnd >= hydra->pbagNum) return 0;

	// pbag -> pgen: los bags [0, pbagEnd) y el pbagEnd que cierra el ultimo.
	for (i = 0; i < pbagEnd; i++) if (hydra->pbags[i].genNdx > hydra->pbags[i + 1].genNdx) return 0;
	pgenEnd = hydra->pbags[pbagEnd].genNdx;
	if (pgenEnd > hydra->pgenNum) return 0;

	// inst -> ibag: cualquier instrumento puede ser alcanzado, y el terminal EOI cierra el ultimo.
	for (i = 0; i + 1 < hydra->instNum; i++) if (hydra->insts[i].instBagNdx > hydra->insts[i + 1].instBagNdx) return 0;
	ibagEnd = hydra->insts[hydra->instNum - 1].instBagNdx;
	if (ibagEnd >= hydra->ibagNum) return 0;

	// ibag -> igen
	for (i = 0; i < ibagEnd; i++) if (hydra->ibags[i].instGenNdx > hydra->ibags[i + 1].instGenNdx) return 0;
	igenEnd = hydra->ibags[ibagEnd].instGenNdx;
	if (igenEnd > hydra->igenNum) return 0;

	// igen -> shdr: el terminal EOS no es una muestra.
	for (i = 0; i < igenEnd; i++)
		if (hydra->igens[i].genOper == GenSampleID && hydra->igens[i].genAmount.wordAmount >= hydra->shdrNum - 1) return 0;
	return 1;
}

// watermelon-audio (REQ-048 S4, D4): UN recorrido para contar y llenar las regiones de un preset. Antes
// el conteo (en `tsf_load_presets`) no heredaba la zona global del preset ni la del instrumento
// y el llenado si: `regionNum` sobraba y las regiones del final quedaban SIN escribir (memoria sin
// inicializar que el render tomaba por regiones validas). Con `out` NULL solo cuenta; con `out` escribe
// las mismas regiones, en el mismo orden, y devuelve cuantas. `regionNum` es lo que se escribio, y el
// indice de region es el que reproduce el lector de moduladores (SoundFontModulatorReader.h).
// watermelon-audio (REQ-048 S5, D8): con `budget` (la pasada de CONTEO; la de llenado lo pasa NULL y no suma) cuenta cada iteracion de
// los cuatro bucles (pbag, pgen, ibag, igen) y devuelve -1 apenas pasa el limite de visitas, o si las regiones no caben en un int.
static int tsf_preset_regions(const struct tsf_hydra* hydra, const struct tsf_hydra_phdr* pphdr, unsigned int fontSampleCount, struct tsf_load_budget* budget, struct tsf_region* out)
{
	enum { GenInstrument = 41, GenSampleID = 53 };
	int regionCount = 0;
	struct tsf_hydra_pbag *ppbag, *ppbagEnd;
	#define TSF_VISIT() do { if (budget && ++budget->visits > budget->visitLimit) return -1; } while (0)
	struct tsf_region globalRegion;
	tsf_region_clear(&globalRegion, TSF_TRUE);

	// Zones.
	for (ppbag = hydra->pbags + pphdr->presetBagNdx, ppbagEnd = hydra->pbags + pphdr[1].presetBagNdx; ppbag != ppbagEnd; ppbag++)
	{
		struct tsf_hydra_pgen *ppgen, *ppgenEnd; struct tsf_hydra_inst *pinst; struct tsf_hydra_ibag *pibag, *pibagEnd; struct tsf_hydra_igen *pigen, *pigenEnd;
		struct tsf_region presetRegion = globalRegion;
		int hadGenInstrument = 0;
		TSF_VISIT();

		// Generators.
		for (ppgen = hydra->pgens + ppbag->genNdx, ppgenEnd = hydra->pgens + ppbag[1].genNdx; ppgen != ppgenEnd; ppgen++)
		{
			TSF_VISIT();
			// Instrument.
			if (ppgen->genOper == GenInstrument)
			{
				struct tsf_region instRegion;
				tsf_u16 whichInst = ppgen->genAmount.wordAmount;
				// watermelon-audio (REQ-048 S2): `>= instNum - 1`, no `>= instNum`. El instrumento w se lee con el w+1 que
				// cierra sus bags (`pinst[1]`): apuntar al terminal EOI leia un registro mas alla de `insts`. Igual en el
				// lector de moduladores (`amount + 1 >= inst.count`), que replica este recorrido.
				if (whichInst >= hydra->instNum - 1) continue;

				tsf_region_clear(&instRegion, TSF_FALSE);
				pinst = &hydra->insts[whichInst];
				for (pibag = hydra->ibags + pinst->instBagNdx, pibagEnd = hydra->ibags + pinst[1].instBagNdx; pibag != pibagEnd; pibag++)
				{
					// Generators.
					struct tsf_region zoneRegion = instRegion;
					int hadSampleID = 0;
					TSF_VISIT();
					for (pigen = hydra->igens + pibag->instGenNdx, pigenEnd = hydra->igens + pibag[1].instGenNdx; pigen != pigenEnd; pigen++)
					{
						TSF_VISIT();
						if (pigen->genOper == GenSampleID)
						{
							struct tsf_hydra_shdr* pshdr;

							//preset region key and vel ranges are a filter for the zone regions
							if (zoneRegion.hikey < presetRegion.lokey || zoneRegion.lokey > presetRegion.hikey) continue;
							if (zoneRegion.hivel < presetRegion.lovel || zoneRegion.lovel > presetRegion.hivel) continue;
							if (presetRegion.lokey > zoneRegion.lokey) zoneRegion.lokey = presetRegion.lokey;
							if (presetRegion.hikey < zoneRegion.hikey) zoneRegion.hikey = presetRegion.hikey;
							if (presetRegion.lovel > zoneRegion.lovel) zoneRegion.lovel = presetRegion.lovel;
							if (presetRegion.hivel < zoneRegion.hivel) zoneRegion.hivel = presetRegion.hivel;

							//sum regions
							tsf_region_operator(&zoneRegion, 0, TSF_NULL, &presetRegion);

							// EG times need to be converted from timecents to seconds.
							tsf_region_envtosecs(&zoneRegion.ampenv, TSF_TRUE);
							tsf_region_envtosecs(&zoneRegion.modenv, TSF_FALSE);

							// LFO times need to be converted from timecents to seconds.
							zoneRegion.delayModLFO = (zoneRegion.delayModLFO < -11950.0f ? 0.0f : tsf_timecents2Secsf(zoneRegion.delayModLFO));
							zoneRegion.delayVibLFO = (zoneRegion.delayVibLFO < -11950.0f ? 0.0f : tsf_timecents2Secsf(zoneRegion.delayVibLFO));

							// Fixup sample positions
							pshdr = &hydra->shdrs[pigen->genAmount.wordAmount];
							zoneRegion.offset += pshdr->start;
							zoneRegion.end += pshdr->end;
							zoneRegion.loop_start += pshdr->startLoop;
							zoneRegion.loop_end += pshdr->endLoop;
							if (pshdr->endLoop > 0) zoneRegion.loop_end -= 1;
							if (zoneRegion.loop_end > fontSampleCount) zoneRegion.loop_end = fontSampleCount;
							if (zoneRegion.pitch_keycenter == -1) zoneRegion.pitch_keycenter = pshdr->originalPitch;
							zoneRegion.tune += pshdr->pitchCorrection;
							zoneRegion.sample_rate = pshdr->sampleRate;
							if (zoneRegion.end && zoneRegion.end < fontSampleCount) zoneRegion.end++;
							else zoneRegion.end = fontSampleCount;

							// MINI-063 (D2, D6): un preset con mas de TSF_MAX_REGIONS_PER_PRESET regiones se rechaza al contar, antes de escribir.
							if (regionCount == TSF_MAX_REGIONS_PER_PRESET) return -1;
							if (out) out[regionCount] = zoneRegion;
							regionCount++;
							hadSampleID = 1;
						}
						else tsf_region_operator(&zoneRegion, pigen->genOper, &pigen->genAmount, TSF_NULL);
					}

					// Handle instrument's global zone.
					if (pibag == hydra->ibags + pinst->instBagNdx && !hadSampleID)
						instRegion = zoneRegion;

					// Modulators (TODO)
					//if (ibag->instModNdx < ibag[1].instModNdx) addUnsupportedOpcode("any modulator");
				}
				hadGenInstrument = 1;
			}
			else tsf_region_operator(&presetRegion, ppgen->genOper, &ppgen->genAmount, TSF_NULL);
		}

		// Modulators (TODO)
		//if (pbag->modNdx < pbag[1].modNdx) addUnsupportedOpcode("any modulator");

		// Handle preset's global zone.
		if (ppbag == hydra->pbags + pphdr->presetBagNdx && !hadGenInstrument)
			globalRegion = presetRegion;
	}
	#undef TSF_VISIT
	return regionCount;
}

// watermelon-audio (REQ-048 S5, D14): el lugar de cada preset es su posicion en el orden por (bank, preset, posicion en el archivo),
// un orden total estricto: el mismo que daba contar, para cada `phdr`, cuantos otros lo preceden (O(P^2): 120 000 `phdr` vacios
// con el mismo `presetBagNdx` tardaban 8,6 s), ahora con un mergesort propio (O(P log P) en el peor caso). Las tres tablas (claves, copia de trabajo y lugar: 8 B + 8 B + 4 B = 20 B por preset) pasan por el
// presupuesto (categoria SCRATCH) y se liberan al terminar, pero el presupuesto no descuenta TSF_FREE: siguen contadas en `budget.total` hasta el final de la carga.
struct tsf_preset_key { tsf_u16 bank, preset; tsf_u32 index; };

static int tsf_preset_key_compare(const void* a, const void* b)
{
	const struct tsf_preset_key *x = (const struct tsf_preset_key*)a, *y = (const struct tsf_preset_key*)b;
	TSF_ORDER_STEP();
	if (x->bank != y->bank) return (x->bank < y->bank ? -1 : 1);
	if (x->preset != y->preset) return (x->preset < y->preset ? -1 : 1);
	return (x->index < y->index ? -1 : (x->index > y->index ? 1 : 0));
}

// Mergesort de abajo hacia arriba: peor caso O(P log P) sea cual sea la entrada (un qsort de libc es un quicksort, y una entrada armada
// lo vuelve cuadratico). `tmp` tiene el tamaño de `keys`. Sin empates (el desempate es el indice), asi que la mezcla no necesita ser estable.
static void tsf_preset_keys_sort(struct tsf_preset_key* keys, struct tsf_preset_key* tmp, size_t n)
{
	size_t width, lo;
	for (width = 1; width < n; width *= 2)
	{
		for (lo = 0; lo < n; lo += 2 * width)
		{
			size_t mid = (n - lo > width ? lo + width : n), hi = (n - lo > 2 * width ? lo + 2 * width : n);
			size_t a = lo, b = mid, o = lo;
			while (a < mid && b < hi) tmp[o++] = (tsf_preset_key_compare(&keys[b], &keys[a]) < 0 ? keys[b++] : keys[a++]);
			while (a < mid) tmp[o++] = keys[a++];
			while (b < hi) tmp[o++] = keys[b++];
		}
		TSF_MEMCPY(keys, tmp, n * sizeof(*keys));
	}
}

static int tsf_load_presets(tsf* res, struct tsf_hydra *hydra, unsigned int fontSampleCount, struct tsf_load_budget* budget)
{
	// Read each preset.
	struct tsf_hydra_phdr *pphdr, *pphdrMax;
	struct tsf_preset_key *keys, *keysTmp; tsf_u32* sortedIndexOf;
	// watermelon-audio (REQ-048 S5, D8): visitas <= max(1 M, 64 x los registros del hydra), contados en la pasada de conteo.
	tsf_u64 records = (tsf_u64)hydra->phdrNum + hydra->pbagNum + hydra->pmodNum + hydra->pgenNum + hydra->instNum + hydra->ibagNum + hydra->imodNum + hydra->igenNum + hydra->shdrNum;
	if (records * TSF_LOAD_VISITS_PER_RECORD > budget->visitLimit) budget->visitLimit = records * TSF_LOAD_VISITS_PER_RECORD;
	res->presetNum = hydra->phdrNum - 1;
	res->presets = (struct tsf_preset*)tsf_budget_malloc(budget, TSF_BUDGET_PRESETS, (tsf_u64)res->presetNum * sizeof(struct tsf_preset));
	if (!res->presets) return 0;
	else { int i; for (i = 0; i != res->presetNum; i++) res->presets[i].regions = TSF_NULL, res->presets[i].ranges = TSF_NULL; }
	keys = (struct tsf_preset_key*)tsf_budget_malloc(budget, TSF_BUDGET_SCRATCH, (tsf_u64)res->presetNum * sizeof(struct tsf_preset_key));
	keysTmp = (struct tsf_preset_key*)tsf_budget_malloc(budget, TSF_BUDGET_SCRATCH, (tsf_u64)res->presetNum * sizeof(struct tsf_preset_key));
	sortedIndexOf = (tsf_u32*)tsf_budget_malloc(budget, TSF_BUDGET_SCRATCH, (tsf_u64)res->presetNum * sizeof(tsf_u32));
	if (!keys || !keysTmp || !sortedIndexOf)
	{
		TSF_FREE(keys); TSF_FREE(keysTmp); TSF_FREE(sortedIndexOf); TSF_FREE(res->presets);
		return 0;
	}
	{
		int i;
		for (i = 0; i != res->presetNum; i++) { keys[i].bank = hydra->phdrs[i].bank; keys[i].preset = hydra->phdrs[i].preset; keys[i].index = (tsf_u32)i; }
		tsf_preset_keys_sort(keys, keysTmp, (size_t)res->presetNum);
		for (i = 0; i != res->presetNum; i++) sortedIndexOf[keys[i].index] = (tsf_u32)i;
	}
	TSF_FREE(keys); TSF_FREE(keysTmp);
	for (pphdr = hydra->phdrs, pphdrMax = pphdr + hydra->phdrNum - 1; pphdr != pphdrMax; pphdr++)
	{
		int sortedIndex = (int)sortedIndexOf[pphdr - hydra->phdrs];
		struct tsf_preset* preset;

		preset = &res->presets[sortedIndex];
		TSF_MEMCPY(preset->presetName, pphdr->presetName, sizeof(preset->presetName));
		preset->presetName[sizeof(preset->presetName)-1] = '\0'; //should be zero terminated in source file but make sure
		preset->bank = pphdr->bank;
		preset->preset = pphdr->preset;
		// watermelon-audio (REQ-048 S4, D4): se cuenta y se llena con el mismo recorrido.
		preset->regionNum = tsf_preset_regions(hydra, pphdr, fontSampleCount, budget, TSF_NULL);
		preset->regions = (preset->regionNum < 0 ? TSF_NULL : (struct tsf_region*)tsf_budget_malloc(budget, TSF_BUDGET_REGIONS, (tsf_u64)preset->regionNum * sizeof(struct tsf_region)));
		// MINI-063 (D2): el arreglo compacto de rangos, cobrado al mismo presupuesto de regiones.
		preset->ranges = (!preset->regions ? TSF_NULL : (unsigned char*)tsf_budget_malloc(budget, TSF_BUDGET_REGIONS, (tsf_u64)preset->regionNum * 4));
		if (!preset->regions || !preset->ranges)
		{
			int i; for (i = 0; i != res->presetNum; i++) { TSF_FREE(res->presets[i].regions); TSF_FREE(res->presets[i].ranges); }
			TSF_FREE(res->presets);
			TSF_FREE(sortedIndexOf);
			return 0;
		}
		tsf_preset_regions(hydra, pphdr, fontSampleCount, TSF_NULL, preset->regions);
		{
			int r; for (r = 0; r != preset->regionNum; r++)
			{
				preset->ranges[4 * r] = preset->regions[r].lokey; preset->ranges[4 * r + 1] = preset->regions[r].hikey;
				preset->ranges[4 * r + 2] = preset->regions[r].lovel; preset->ranges[4 * r + 3] = preset->regions[r].hivel;
			}
		}
	}
	TSF_FREE(sortedIndexOf);
	return 1;
}

#ifdef STB_VORBIS_INCLUDE_STB_VORBIS_H
// watermelon-audio (REQ-048 S3, D1): sin un buffer propio, stb_vorbis le pide al heap lo que diga el
// header del Ogg (hasta ~2 GB con 8 KB de archivo, y segundos de CPU inicializandolo) antes de poder
// fallar. Con un `stb_vorbis_alloc` todo sale de un buffer de este tamaño, y un Ogg que necesita mas es
// un error de decodificacion, o sea un font rechazado. El catalogo de NoisyPad usa a lo sumo 207 KB
// por muestra (medido el 30/11). Un buffer por carga: lo pide el primer Ogg, lo reusan los siguientes
// (cada decoder se cierra antes de abrir el que sigue) y lo libera `tsf_load`. REQ-048 S5: lo cuenta el presupuesto (categoria STB).

static int tsf_decode_ogg(const tsf_u8 *pSmpl, const tsf_u8 *pSmplEnd, float** pRes, tsf_u32* pResNum, tsf_u32* pResMax, tsf_u32 resInitial, char** pVorbisBuffer, struct tsf_load_budget* budget)
{
	float *res = *pRes; tsf_u32 resNum = *pResNum; stb_vorbis *v;
	stb_vorbis_alloc vorbisMem;

	// watermelon-audio (REQ-048 S5, D15): el rango se cobra ANTES de abrirlo (un `smpo` abre el chunk entero, una sola vez: 1 x smpl).
	if (!tsf_budget_charge_ogg_open(budget, (tsf_u64)(pSmplEnd - pSmpl))) return 0;
	// El unico punto donde se reserva la memoria del decoder.
	if (!*pVorbisBuffer && !(*pVorbisBuffer = (char*)tsf_budget_malloc(budget, TSF_BUDGET_STB, TSF_VORBIS_BUFFER_SIZE))) return 0;
	vorbisMem.alloc_buffer = *pVorbisBuffer;
	vorbisMem.alloc_buffer_length_in_bytes = TSF_VORBIS_BUFFER_SIZE;

	// Use whatever stb_vorbis API that is available (either pull or push)
	#if !defined(STB_VORBIS_NO_PULLDATA_API) && !defined(STB_VORBIS_NO_FROMMEMORY)
	v = stb_vorbis_open_memory(pSmpl, (int)(pSmplEnd - pSmpl), TSF_NULL, &vorbisMem);
	#else
	{ int use, err; v = stb_vorbis_open_pushdata(pSmpl, (int)(pSmplEnd - pSmpl), &use, &err, &vorbisMem); pSmpl += use; }
	#endif
	if (v == TSF_NULL) return 0;

	for (;;)
	{
		float** outputs; int n_samples;

		// Decode one frame of vorbis samples with whatever stb_vorbis API that is available
		#if !defined(STB_VORBIS_NO_PULLDATA_API) && !defined(STB_VORBIS_NO_FROMMEMORY)
		n_samples = stb_vorbis_get_frame_float(v, TSF_NULL, &outputs);
		if (!n_samples) break;
		#else
		if (pSmpl >= pSmplEnd) break;
		{ int use = stb_vorbis_decode_frame_pushdata(v, pSmpl, (int)(pSmplEnd - pSmpl), TSF_NULL, &outputs, &n_samples); pSmpl += use; }
		if (!n_samples) continue;
		#endif

		// Expand our output buffer if necessary then copy over the decoded frame samples
		// watermelon-audio (REQ-048 S5, D2/D3): los floats producidos se chequean contra el presupuesto ANTES de cada crecimiento
		// (`need` en 64 bits: `resNum += n_samples` daba la vuelta) y el crecimiento esta acotado a el.
		// watermelon-audio (REQ-048 S4, 4.9): `*pRes` es el unico dueno del buffer y siempre apunta a uno valido; si el crecimiento
		// falla el buffer anterior sigue siendo valido y lo libera el llamador, una vez.
		{
			const tsf_u64 need = (tsf_u64)resNum + (tsf_u32)n_samples;
			if (need > *pResMax)
			{
				if (!tsf_budget_grow_floats(budget, pRes, pResMax, need, resInitial)) { stb_vorbis_close(v); return 0; }
				res = *pRes;
			}
			resNum = (tsf_u32)need;
		}
		TSF_MEMCPY(res + resNum - n_samples, outputs[0], n_samples * sizeof(float));
		*pResNum = resNum;
	}
	stb_vorbis_close(v);
	return 1;
}

static int tsf_decode_sf3_samples(const void* rawBuffer, float** pFloatBuffer, unsigned int* pSmplCount, struct tsf_hydra *hydra, char** pVorbisBuffer, struct tsf_load_budget* budget)
{
	const tsf_u8* smplBuffer = (const tsf_u8*)rawBuffer;
	tsf_u32 smplLength = *pSmplCount, resNum = 0, resMax = 0, resInitial = (smplLength > 0x100000 ? (smplLength & ~0xFFFFF) : 65536);
	float *res = TSF_NULL;
	int i, shdrLast = hydra->shdrNum - 1, is_sf3 = 0, anyCompressed = 0;
	// watermelon-audio (REQ-048 S5, D3): un SF2 (ninguna muestra comprimida) convierte el chunk entero y nada mas: UNA reserva exacta
	// de smpl/2 floats mas la guarda, en vez de la inicial de ~4x que se recortaba despues (el pico de FluidR3 bajaba 740 -> 447 MB).
	// SF3 y `smpo` crecen con el presupuesto (no con el largo declarado: GeneralUser y MuseScore decodifican mas que su granule).
	for (i = 0; i <= shdrLast; i++) if (hydra->shdrs[i].sampleType & 0x30) anyCompressed = 1;
	if (!anyCompressed)
	{
		res = (float*)tsf_budget_malloc(budget, TSF_BUDGET_FLOATS, ((tsf_u64)(smplLength / 2) + 1) * sizeof(float));
		if (!res) return 0;
		resMax = smplLength / 2;
	}
	for (i = 0; i <= shdrLast; i++)
	{
		struct tsf_hydra_shdr *shdr = &hydra->shdrs[i];
		if (shdr->sampleType & 0x30) // compression flags (sometimes Vorbis flag)
		{
			const tsf_u8 *pSmpl, *pSmplEnd;
			// watermelon-audio (REQ-048 S2, F6/F7 de S0): en SF3 `start`/`end` son BYTES de `smpl`, y
			// nadie los acotaba. Un `end` mas alla del chunk le pasaba a stb_vorbis un buffer que no
			// existe (F6, que se ve como un overflow de stb aunque la causa es esta), y un `start`
			// fuera leia la marca OggS fuera del heap (F7). Un rango que sale del chunk rechaza el
			// font; uno vacio, corto o al reves se saltea como antes (`pSmpl + 4 > pSmplEnd`), ahora
			// en enteros y sin calcular un puntero fuera del buffer.
			if (shdr->end > smplLength) { TSF_FREE(res); return 0; }
			if (shdr->start > shdr->end || shdr->end - shdr->start < 4 || !TSF_FourCCEquals((smplBuffer + shdr->start), "OggS"))
			{
				shdr->start = shdr->end = shdr->startLoop = shdr->endLoop = 0;
				continue;
			}
			pSmpl = smplBuffer + shdr->start; pSmplEnd = smplBuffer + shdr->end;

			// Fix up sample indices in shdr (end index is set after decoding)
			shdr->start = resNum;
			shdr->startLoop += resNum;
			shdr->endLoop += resNum;
			if (!tsf_decode_ogg(pSmpl, pSmplEnd, &res, &resNum, &resMax, resInitial, pVorbisBuffer, budget)) { TSF_FREE(res); return 0; }
			shdr->end = resNum;
			is_sf3 = 1;
		}
		else // raw PCM sample
		{
			// watermelon-audio (REQ-048 S2, F8 de S0): el tramo de `smpl` se calcula en POSICIONES
			// (shorts), no en punteros. Antes `in` salia de `smpl + resNum - (resNum - start)`: con un
			// `start` mayor que lo ya decodificado la resta da la vuelta y `in` caia 4 GB antes del
			// buffer (BUS/HBO/OOM). Ademas el tramo cerraba en `smplBuffer + smplLength` como `short*`:
			// con `smpl` impar, que 2.2c vuelve cargable, el ultimo short leia un byte de mas.
			float *out; const short *in; tsf_u32 smplShorts = smplLength / 2, inPos = resNum, inEnd, oldResNum = resNum, len; tsf_u64 need;
			if (is_sf3) // Fix up sample indices in shdr
			{
				tsf_u32 fix_offset;
				// tsf supone que una muestra PCM de un SF3 empieza antes de lo ya decodificado (en un
				// SF3 legitimo es el EOS con start 0, o datos que el Ogg previo expande); si no, la
				// cuenta de abajo no tiene sentido y antes leia fuera del heap: se rechaza el font.
				// Salvo el EOS que apunta al final de `smpl` (la convencion de GeneralUser,
				// start = smplLength/2): no hay nada que convertir, y en un SF3 de muestras cortas,
				// donde los encabezados Ogg pesan mas que lo decodificado, queda mas alla de resNum.
				// Ninguna region lo referencia (sampleID < shdrNum - 1, tsf_hydra_valid).
				if (shdr->start > resNum && i == shdrLast && shdr->start == smplShorts) continue;
				if (shdr->start > resNum) { TSF_FREE(res); return 0; }
				fix_offset = resNum - shdr->start;
				inPos = shdr->start;
				shdr->start = resNum;
				shdr->end += fix_offset;
				shdr->startLoop += fix_offset;
				shdr->endLoop += fix_offset;
			}
			// El tramo cierra en el final de `smpl` si lo pasa (y el EOS, siempre), como antes; uno que
			// empieza al final o despues no convierte nada. Sin sumar `inPos + len`, que da la vuelta.
			len = (shdr->end >= shdr->endLoop ? shdr->end : shdr->endLoop) - resNum;
			inEnd = (i == shdrLast || inPos >= smplShorts || len > smplShorts - inPos ? smplShorts : inPos + len);
			if (inEnd <= inPos) continue;

			// expand our output buffer if necessary then convert the PCM data from short to float
			// watermelon-audio (REQ-048 S5, D2/D3): el PCM reconvertido tambien cuenta en los floats producidos.
			need = (tsf_u64)resNum + (inEnd - inPos);
			if (need > resMax && !tsf_budget_grow_floats(budget, &res, &resMax, need, resInitial)) { TSF_FREE(res); return 0; }
			resNum = (tsf_u32)need;

			// Convert the samples from short to float
			for (out = res + oldResNum, in = (const short*)smplBuffer + inPos; inPos < inEnd; inPos++)
				*(out++) = (float)(*(in++) / 32767.0);
		}
	}

	// Trim the sample buffer down then return success (unless out of memory)
	// La guarda de D5 queda en el buffer (`resNum + 1` floats): el cierre de `tsf_load` ya no tiene que crecerlo.
	if (!res || !resNum) { TSF_FREE(res); return 0; }
	*pFloatBuffer = res;
	tsf_budget_trim_floats(budget, pFloatBuffer, resNum);
	*pSmplCount = resNum;
	return 1;
}
#endif

static int tsf_load_samples(void** pRawBuffer, float** pFloatBuffer, unsigned int* pSmplCount, struct tsf_riffchunk *chunkSmpl, struct tsf_stream* stream, char** pVorbisBuffer, struct tsf_load_budget* budget)
{
	#ifdef STB_VORBIS_INCLUDE_STB_VORBIS_H
	// With OGG Vorbis support we cannot pre-allocate the memory for tsf_decode_sf3_samples
	tsf_u32 resNum, resMax;
	*pSmplCount = chunkSmpl->size;
	tsf_budget_set_float_limit(budget, chunkSmpl->size); // watermelon-audio (REQ-048 S5, D2)
	*pRawBuffer = (void*)tsf_budget_malloc(budget, TSF_BUDGET_RAW, *pSmplCount);
	// watermelon-audio (REQ-048 S4, D7): la lectura corta rechaza (antes se tomaba como buena).
	if (!*pRawBuffer || !tsf_stream_read_exact(stream, *pRawBuffer, chunkSmpl->size)) return 0;
	if (chunkSmpl->id[3] != 'o') return 1;

	// Decode custom .sfo 'smpo' format where all samples are in a single ogg stream
	resNum = resMax = 0;
	if (!tsf_decode_ogg((tsf_u8*)*pRawBuffer, (tsf_u8*)*pRawBuffer + chunkSmpl->size, pFloatBuffer, &resNum, &resMax, 65536, pVorbisBuffer, budget)) return 0;
	if (!*pFloatBuffer || !resNum) return 0;
	tsf_budget_trim_floats(budget, pFloatBuffer, resNum); // con la guarda de D5
	*pSmplCount = resNum;
	return 1;
	#else
	// watermelon-audio (REQ-048 S4, D7): rama sin SF3 (lectura exacta, buffer propio; nunca se compila en los targets que shippeamos).
	// Inline convert the samples from short to float
	float *res, *out; const short *in;
	(void)pRawBuffer; (void)pVorbisBuffer;
	*pSmplCount = chunkSmpl->size / (unsigned int)sizeof(short);
	*pFloatBuffer = (float*)tsf_budget_malloc(budget, TSF_BUDGET_FLOATS, (tsf_u64)*pSmplCount * sizeof(float));
	if (!*pFloatBuffer || !tsf_stream_read_exact(stream, *pFloatBuffer, chunkSmpl->size)) return 0;
	for (res = *pFloatBuffer, out = res + *pSmplCount, in = (short*)res + *pSmplCount; out != res;)
		*(--out) = (float)(*(--in) / 32767.0);
	return 1;
	#endif
}

static int tsf_voice_envelope_release_samples(struct tsf_voice_envelope* e, float outSampleRate)
{
	return (int)((e->parameters.release <= 0 ? TSF_FASTRELEASETIME : e->parameters.release) * outSampleRate);
}

static void tsf_voice_envelope_nextsegment(struct tsf_voice_envelope* e, short active_segment, float outSampleRate)
{
	switch (active_segment)
	{
		case TSF_SEGMENT_NONE:
			e->samplesUntilNextSegment = (int)(e->parameters.delay * outSampleRate);
			if (e->samplesUntilNextSegment > 0)
			{
				e->segment = TSF_SEGMENT_DELAY;
				e->segmentIsExponential = TSF_FALSE;
				e->level = 0.0;
				e->slope = 0.0;
				return;
			}
			/* fall through */
		case TSF_SEGMENT_DELAY:
			e->samplesUntilNextSegment = (int)(e->parameters.attack * outSampleRate);
			if (e->samplesUntilNextSegment > 0)
			{
				// watermelon-audio (MINI-026): el ataque del mod env NO escala por velocity. El
				// `attack * (145 - vel) / 144` original era un SFZ-ismo (a v=127 duraba 1/8 del
				// generador): SF2 §8.1.2 #26 define attackModEnv como el tiempo hasta el pico, y
				// FluidSynth lo respeta. Medido en el spec-test #2: tsf llegaba a +1200 c en
				// 0,125 s donde la referencia tarda 1 s.
				e->segment = TSF_SEGMENT_ATTACK;
				e->segmentIsExponential = TSF_FALSE;
				e->level = 0.0f;
				e->slope = 1.0f / e->samplesUntilNextSegment;
				return;
			}
			/* fall through */
		case TSF_SEGMENT_ATTACK:
			e->samplesUntilNextSegment = (int)(e->parameters.hold * outSampleRate);
			if (e->samplesUntilNextSegment > 0)
			{
				e->segment = TSF_SEGMENT_HOLD;
				e->segmentIsExponential = TSF_FALSE;
				e->level = 1.0f;
				e->slope = 0.0f;
				return;
			}
			/* fall through */
		case TSF_SEGMENT_HOLD:
			e->samplesUntilNextSegment = (int)(e->parameters.decay * outSampleRate);
			if (e->samplesUntilNextSegment > 0)
			{
				e->segment = TSF_SEGMENT_DECAY;
				e->level = 1.0f;
				if (e->isAmpEnv)
				{
					// watermelon-audio (MINI-026): 100 dB en el tiempo declarado, no 80,13.
					// El -9.226 original venia de LinuxSampler (SFZ) y hacia que decay y release
					// recorrieran 20*log10(e^-9.226) = 80,13 dB en el tiempo del generador. SF2
					// §8.1.2 #36/#38 fija el rango en 100 dB ("if the sustain level were -100dB,
					// the Volume Envelope Decay Time would be the time spent in decay phase";
					// "until 100dB attenuation were reached"). Medido en el spec-test: la
					// pendiente del decay de #3 salia 2,46 dB/0,25 s donde FluidSynth da 2,96
					// (80/96 = 0,833, al decimo) y la release de #1 a 80,2 dB/s. FluidSynth usa
					// 96 (su FLUID_PEAK_ATTENUATION); el spec dice 100 y eso es lo que va.
					// TSF_ENVELOPE_FULL_RANGE_LN = ln(10^(-100/20)) = -5 ln 10.
					float mysterySlope = TSF_ENVELOPE_FULL_RANGE_LN / e->samplesUntilNextSegment;
					e->slope = TSF_EXPF(mysterySlope);
					e->segmentIsExponential = TSF_TRUE;
					if (e->parameters.sustain > 0.0f)
					{
						// SF2-style decay: "decay" es el tiempo que tardaria en llegar a cero
						// (-100 dB), no al sustain; el decay real dura hasta alcanzar el sustain.
						e->samplesUntilNextSegment = (int)(TSF_LOG(e->parameters.sustain) / mysterySlope);
					}
				}
				else
				{
					e->slope = -1.0f / e->samplesUntilNextSegment;
					e->samplesUntilNextSegment = (int)(e->parameters.decay * (1.0f - e->parameters.sustain) * outSampleRate);
					e->segmentIsExponential = TSF_FALSE;
				}
				return;
			}
			/* fall through */
		case TSF_SEGMENT_DECAY:
			e->segment = TSF_SEGMENT_SUSTAIN;
			e->level = e->parameters.sustain;
			e->slope = 0.0f;
			e->samplesUntilNextSegment = 0x7FFFFFFF;
			e->segmentIsExponential = TSF_FALSE;
			return;
		case TSF_SEGMENT_SUSTAIN:
			e->segment = TSF_SEGMENT_RELEASE;
			e->samplesUntilNextSegment = tsf_voice_envelope_release_samples(e, outSampleRate);
			if (e->isAmpEnv)
			{
				// watermelon-audio (MINI-026): la release tambien recorre 100 dB en el tiempo
				// declarado, desde el nivel actual (spec #38). Ver el decay, mas arriba.
				float mysterySlope = TSF_ENVELOPE_FULL_RANGE_LN / e->samplesUntilNextSegment;
				e->slope = TSF_EXPF(mysterySlope);
				e->segmentIsExponential = TSF_TRUE;
			}
			else
			{
				// watermelon-audio (MINI-026): la release del mod env recorre el 100 % del
				// rango en el tiempo declarado (spec #30: "the time for a 100% change in the
				// Modulation Envelope value during release phase"), asi que desde el sustain al
				// 50 % tarda la mitad. El original iba a `-level / T`: desde cualquier nivel
				// tardaba T entero. Medido en #2: +220 c a 0,5 s del note-off donde va 0.
				float fullRangeSamples = (float)e->samplesUntilNextSegment;
				e->slope = -1.0f / fullRangeSamples;
				e->samplesUntilNextSegment = (int)(e->level * fullRangeSamples);
				if (e->samplesUntilNextSegment < 1) e->samplesUntilNextSegment = 1;
				e->segmentIsExponential = TSF_FALSE;
			}
			return;
		case TSF_SEGMENT_RELEASE:
		default:
			e->segment = TSF_SEGMENT_DONE;
			e->segmentIsExponential = TSF_FALSE;
			e->level = e->slope = 0.0f;
			e->samplesUntilNextSegment = 0x7FFFFFF;
	}
}

static void tsf_voice_envelope_setup(struct tsf_voice_envelope* e, struct tsf_envelope* new_parameters, int midiNoteNumber, short midiVelocity, TSF_BOOL isAmpEnv, float outSampleRate)
{
	e->parameters = *new_parameters;
	if (e->parameters.keynumToHold)
	{
		e->parameters.hold += e->parameters.keynumToHold * (60.0f - midiNoteNumber);
		e->parameters.hold = (e->parameters.hold < -10000.0f ? 0.0f : tsf_timecents2Secsf(e->parameters.hold));
	}
	if (e->parameters.keynumToDecay)
	{
		e->parameters.decay += e->parameters.keynumToDecay * (60.0f - midiNoteNumber);
		e->parameters.decay = (e->parameters.decay < -10000.0f ? 0.0f : tsf_timecents2Secsf(e->parameters.decay));
	}
	e->midiVelocity = midiVelocity;
	e->isAmpEnv = isAmpEnv;
	tsf_voice_envelope_nextsegment(e, TSF_SEGMENT_NONE, outSampleRate);
}

// watermelon-audio (MINI-026): el valor del mod env que consumen pitch y filtro. Durante el
// ataque es CONVEXO sobre el nivel lineal: SF2 §8.1.2 #26 ("the attack is convex") y §9.1.7
// ("rises in a convex curve to a value of one"). El spec no da la formula; la referencia
// (FluidSynth 2.6.0, fluid_rvoice.c: `fluid_convex(127 * modenv)`) es
//     1 + (40/96) * log10(x)
// —la curva de sus controladores convexos— y el spec-test #2 la mide: 48 % a 50 ms, 60 % a
// 100 ms, 88 % a 500 ms de un ataque de 1 s (0,458 / 0,583 / 0,875 por la formula). Fuera del
// ataque el valor es el nivel, lineal, como dice el spec para decay y release.
static float tsf_voice_envelope_modvalue(const struct tsf_voice_envelope* e)
{
	float x = e->level;
	if (e->segment != TSF_SEGMENT_ATTACK) return x;
	if (x <= 0.0f) return 0.0f;
	if (x >= 1.0f) return 1.0f;
	return 1.0f + (40.0f / 96.0f) * (TSF_LOG(x) / 2.302585093f);
}

static void tsf_voice_envelope_process(struct tsf_voice_envelope* e, int numSamples, float outSampleRate)
{
	if (e->slope)
	{
		if (e->segmentIsExponential) e->level *= TSF_POWF(e->slope, (float)numSamples);
		else e->level += (e->slope * numSamples);
	}
	if ((e->samplesUntilNextSegment -= numSamples) <= 0)
		tsf_voice_envelope_nextsegment(e, e->segment, outSampleRate);
}

// watermelon-audio (REQ-041 S1): el Q del low-pass como lo lee FluidSynth 2.6.0
// (fluid_iir_filter_q_from_dB). `initialFilterQ` viene en centibeles (SF2 8.1.3 #9,
// 0..960); se clipea a 0..96 dB y se le resta 3,01 dB ANTES de pasarlo a lineal, para que
// Q = 0 sea un Butterworth (q = 0,707: -3,01 dB en fc, sin joroba) y Q_dB sea la altura del
// pico sobre la respuesta SIN resonancia. tsf usaba 10^(Q/20): +3 dB de resonancia a
// cualquier Q, y a Q = 0 una joroba que el spec dice que no deberia estar. Es UNA escritura
// para los dos caminos por los que llega el Q (tsf_note_on y tsf_ext_voice_set_filter_q).
static void tsf_voice_lowpass_set_q(struct tsf_voice_lowpass* e, float qCentibels)
{
	double qDB = qCentibels / 10.0, q;
	if (qDB < 0.0) qDB = 0.0; else if (qDB > 96.0) qDB = 96.0;
	q = TSF_POW(10.0, (qDB - 3.01) / 20.0);
	e->QInv = 1.0 / q;
	// SF2 p. 59: "gain reduction equal to half the height of the resonance peak": 1/sqrt(q),
	// o sea -(Q_dB - 3,01)/2 dB. A Q = 0 es +1,505 dB en TODA voz — el "-1,43 global" que
	// #1/#11 del spec-test tenian anotado sin dueño desde MINI-026. Entra en los coeficientes
	// del numerador en tsf_voice_lowpass_setup.
	e->gain = 1.0 / TSF_POW(q, 0.5);
}

static void tsf_voice_lowpass_setup(struct tsf_voice_lowpass* e, float Fc)
{
	// Lowpass filter from http://www.earlevel.com/main/2012/11/26/biquad-c-source-code/
	double K = TSF_TAN(TSF_PI * Fc), KK = K * K;
	double norm = 1 / (1 + K * e->QInv + KK);
	e->a0 = KK * norm * e->gain; // REQ-041 S1: el 1/sqrt(q) va en el numerador (b0 = b2)
	e->a1 = 2 * e->a0;
	e->b1 = 2 * (KK - 1) * norm;
	e->b2 = (1 - K * e->QInv + KK) * norm;
}

// watermelon-audio (REQ-041 S1): el corte en cents absolutos, CLAMPEADO a [5 Hz, 0,45·sr]
// como FluidSynth 2.6.0 (fluid_iir_filter_calc), y el filtro corre SIEMPRE. tsf lo apagaba si
// fc >= 0,499·sr (y ponia fc = 1 si los cents pasaban de 13500): con q = 0,707 el filtro en
// 0,45·sr no es un bypass (-3,01 dB en fc), asi que apagarlo no era una optimizacion sino otra
// respuesta; y a rates bajos es el anti-alias. Los tres sitios que ponian el corte (note_on,
// el bloque dinamico del render y tsf_ext) pasan por aca. `active` queda como campo: produccion
// lo deja en TSF_TRUE y solo la sonda de tests lo apaga (tsf_ext_voice_bypass_lowpass).
static void tsf_voice_lowpass_setup_cents(struct tsf_voice_lowpass* e, float cents, float outSampleRate)
{
	float fc = tsf_cents2Hertz(cents), hi = 0.45f * outSampleRate;
	if (fc < 5.0f) fc = 5.0f; else if (fc > hi) fc = hi;
	tsf_voice_lowpass_setup(e, fc / outSampleRate);
}

static float tsf_voice_lowpass_process(struct tsf_voice_lowpass* e, double In)
{
	double Out = In * e->a0 + e->z1; e->z1 = In * e->a1 + e->z2 - e->b1 * Out; e->z2 = In * e->a0 - e->b2 * Out; return (float)Out;
}

static void tsf_voice_lfo_setup(struct tsf_voice_lfo* e, float delay, int freqCents, float outSampleRate)
{
	e->samplesUntil = (int)(delay * outSampleRate);
	e->delta = (4.0f * tsf_cents2Hertz((float)freqCents) / outSampleRate);
	e->level = 0;
}

static void tsf_voice_lfo_process(struct tsf_voice_lfo* e, int blockSamples)
{
	if (e->samplesUntil > blockSamples) { e->samplesUntil -= blockSamples; return; }
	e->level += e->delta * blockSamples;
	if      (e->level >  1.0f) { e->delta = -e->delta; e->level =  2.0f - e->level; }
	else if (e->level < -1.0f) { e->delta = -e->delta; e->level = -2.0f - e->level; }
}

static void tsf_voice_kill(struct tsf_voice* v)
{
	v->playingPreset = -1;
}

static void tsf_voice_end(tsf* f, struct tsf_voice* v)
{
	// if maxVoiceNum is set, assume that voice rendering and note queuing are on separate threads
	// so to minimize the chance that voice rendering would advance the segment at the same time
	// we just do it twice here and hope that it sticks
	int repeats = (f->maxVoiceNum ? 2 : 1);
	while (repeats--)
	{
		tsf_voice_envelope_nextsegment(&v->ampenv, TSF_SEGMENT_SUSTAIN, f->outSampleRate);
		tsf_voice_envelope_nextsegment(&v->modenv, TSF_SEGMENT_SUSTAIN, f->outSampleRate);
		if (v->region->loop_mode == TSF_LOOPMODE_SUSTAIN)
		{
			// Continue playing, but stop looping.
			v->loopEnd = v->loopStart;
		}
	}
}

static void tsf_voice_endquick(tsf* f, struct tsf_voice* v)
{
	// if maxVoiceNum is set, assume that voice rendering and note queuing are on separate threads
	// so to minimize the chance that voice rendering would advance the segment at the same time
	// we just do it twice here and hope that it sticks
	int repeats = (f->maxVoiceNum ? 2 : 1);
	while (repeats--)
	{
		v->ampenv.parameters.release = 0.0f; tsf_voice_envelope_nextsegment(&v->ampenv, TSF_SEGMENT_SUSTAIN, f->outSampleRate);
		v->modenv.parameters.release = 0.0f; tsf_voice_envelope_nextsegment(&v->modenv, TSF_SEGMENT_SUSTAIN, f->outSampleRate);
	}
}

static void tsf_voice_calcpitchratio(struct tsf_voice* v, float pitchShift, float outSampleRate)
{
	// watermelon-audio (MINI-025): coarseTune (51), fineTune (52) y el pitchCorrection del
	// sample (que el loader ya sumo a `tune`) son OFFSETS ABSOLUTOS de pitch (SF2 §8.1.2);
	// scaleTuning (56) escala SOLO la distancia entre la tecla y la raiz. Upstream los metia
	// adentro del producto: con scaleTuning 0 la afinacion fina desaparecia y con 50 entraba
	// a la mitad (spec-test #3/#4/#8: 375,00 Hz donde el sample corregido a -23 c da 370,05).
	// Es lo que FluidSynth 2.6.0 hace: `pitch = scaletune*(key - root) + root + 100*coarse
	// + fine` sobre `root_pitch_hz = ct2hz(root - pitchadj)`, o sea los tres afuera.
	double keytracked = (v->playingKey - v->region->pitch_keycenter) * (v->region->pitch_keytrack / 100.0);
	double adjustedPitch = v->region->pitch_keycenter + keytracked + v->region->transpose + v->region->tune / 100.0;
	if (pitchShift) adjustedPitch += pitchShift;
	v->pitchInputTimecents = adjustedPitch * 100.0;
	v->pitchOutputFactor = v->region->sample_rate / (tsf_timecents2Secsd(v->region->pitch_keycenter * 100.0) * outSampleRate);
}

static void tsf_voice_render(tsf* f, struct tsf_voice* v, float* outputBuffer, int numSamples)
{
	struct tsf_region* region = v->region;
	float* input = f->fontSamples;
	float* outL = outputBuffer;
	float* outR = (f->outputmode == TSF_STEREO_UNWEAVED ? outL + numSamples : TSF_NULL);

	// Cache some values, to give them at least some chance of ending up in registers.
	// watermelon-audio (MINI-027): el filtro se lee de la VOZ, no de la region (ver tsf_voice).
	TSF_BOOL updateModEnv = (region->modEnvToPitch || v->modEnvToFilterFc != 0.0f);
	TSF_BOOL updateModLFO = (v->modlfo.delta && (region->modLfoToPitch || region->modLfoToFilterFc || region->modLfoToVolume));
	TSF_BOOL updateVibLFO = (v->viblfo.delta && (region->vibLfoToPitch));
	TSF_BOOL isLooping    = (v->loopStart < v->loopEnd);
	unsigned int tmpLoopStart = v->loopStart, tmpLoopEnd = v->loopEnd;
	double tmpSampleEndDbl = (double)region->end, tmpLoopEndDbl = (double)tmpLoopEnd + 1.0;
	double tmpSourceSamplePosition = v->sourceSamplePosition;
	struct tsf_voice_lowpass tmpLowpass = v->lowpass;

	TSF_BOOL dynamicLowpass = (region->modLfoToFilterFc || v->modEnvToFilterFc != 0.0f);
	float tmpSampleRate = f->outSampleRate, tmpInitialFilterFc, tmpModLfoToFilterFc, tmpModEnvToFilterFc;

	TSF_BOOL dynamicPitchRatio = (region->modLfoToPitch || region->modEnvToPitch || region->vibLfoToPitch);
	double pitchRatio;
	float tmpModLfoToPitch, tmpVibLfoToPitch, tmpModEnvToPitch;

	TSF_BOOL dynamicGain = (region->modLfoToVolume != 0);
	float noteGain = 0, tmpModLfoToVolume;

	// watermelon-audio (REQ-040): los buses de sends de esta llamada (mono, una muestra por
	// frame), o NULL. Solo el modo entrelazado los alimenta: es el unico que usa el motor.
	float *sendReverb = f->sendReverbBus, *sendChorus = f->sendChorusBus, sendReverbGain, sendChorusGain;

	if (dynamicLowpass) tmpInitialFilterFc = v->initialFilterFc, tmpModLfoToFilterFc = (float)region->modLfoToFilterFc, tmpModEnvToFilterFc = v->modEnvToFilterFc;
	else tmpInitialFilterFc = 0, tmpModLfoToFilterFc = 0, tmpModEnvToFilterFc = 0;

	if (dynamicPitchRatio) pitchRatio = 0, tmpModLfoToPitch = (float)region->modLfoToPitch, tmpVibLfoToPitch = (float)region->vibLfoToPitch, tmpModEnvToPitch = (float)region->modEnvToPitch;
	else pitchRatio = tsf_timecents2Secsd(v->pitchInputTimecents) * v->pitchOutputFactor, tmpModLfoToPitch = 0, tmpVibLfoToPitch = 0, tmpModEnvToPitch = 0;

	if (dynamicGain) tmpModLfoToVolume = (float)region->modLfoToVolume * 0.1f;
	else noteGain = tsf_decibelsToGain(v->noteGainDB), tmpModLfoToVolume = 0;

	while (numSamples)
	{
		float gainMono, gainLeft, gainRight;
		int blockSamples = (numSamples > TSF_RENDER_EFFECTSAMPLEBLOCK ? TSF_RENDER_EFFECTSAMPLEBLOCK : numSamples);
		numSamples -= blockSamples;

		if (dynamicLowpass)
		{
			float fres = tmpInitialFilterFc + v->modlfo.level * tmpModLfoToFilterFc + tsf_voice_envelope_modvalue(&v->modenv) * tmpModEnvToFilterFc;
			tsf_voice_lowpass_setup_cents(&tmpLowpass, fres, tmpSampleRate); // REQ-041 S1: clampeado, nunca apagado
		}

		if (dynamicPitchRatio)
			pitchRatio = tsf_timecents2Secsd(v->pitchInputTimecents + (v->modlfo.level * tmpModLfoToPitch + v->viblfo.level * tmpVibLfoToPitch + tsf_voice_envelope_modvalue(&v->modenv) * tmpModEnvToPitch)) * v->pitchOutputFactor;

		if (dynamicGain)
			noteGain = tsf_decibelsToGain(v->noteGainDB + (v->modlfo.level * tmpModLfoToVolume));

		gainMono = noteGain * v->ampenv.level;

		// Update EG.
		tsf_voice_envelope_process(&v->ampenv, blockSamples, tmpSampleRate);
		if (updateModEnv) tsf_voice_envelope_process(&v->modenv, blockSamples, tmpSampleRate);

		// Update LFOs.
		if (updateModLFO) tsf_voice_lfo_process(&v->modlfo, blockSamples);
		if (updateVibLFO) tsf_voice_lfo_process(&v->viblfo, blockSamples);

		switch (f->outputmode)
		{
			case TSF_STEREO_INTERLEAVED:
				gainLeft = gainMono * v->panFactorLeft, gainRight = gainMono * v->panFactorRight;
				// watermelon-audio (REQ-040): la ganancia de cada send, resuelta por bloque. Sin
				// bus (o send 0) la rama por muestra no toca nada y la salida es la de siempre.
				sendReverbGain = (sendReverb ? gainMono * v->reverbSend : 0.0f);
				sendChorusGain = (sendChorus ? gainMono * v->chorusSend : 0.0f);
				while (blockSamples-- && tmpSourceSamplePosition < tmpSampleEndDbl)
				{
					unsigned int pos = (unsigned int)tmpSourceSamplePosition, nextPos = (pos >= tmpLoopEnd && isLooping ? tmpLoopStart : pos + 1);

					// Simple linear interpolation.
					float alpha = (float)(tmpSourceSamplePosition - pos), val = (input[pos] * (1.0f - alpha) + input[nextPos] * alpha);

					// Low-pass filter.
					if (tmpLowpass.active) val = tsf_voice_lowpass_process(&tmpLowpass, val);

					*outL++ += val * gainLeft;
					*outL++ += val * gainRight;
					if (sendReverbGain != 0.0f) *sendReverb += val * sendReverbGain;
					if (sendChorusGain != 0.0f) *sendChorus += val * sendChorusGain;
					sendReverb += (sendReverb != TSF_NULL); sendChorus += (sendChorus != TSF_NULL);

					// Next sample.
					tmpSourceSamplePosition += pitchRatio;
					if (tmpSourceSamplePosition >= tmpLoopEndDbl && isLooping) tmpSourceSamplePosition -= (tmpLoopEnd - tmpLoopStart + 1.0);
				}
				break;

			case TSF_STEREO_UNWEAVED:
				gainLeft = gainMono * v->panFactorLeft, gainRight = gainMono * v->panFactorRight;
				while (blockSamples-- && tmpSourceSamplePosition < tmpSampleEndDbl)
				{
					unsigned int pos = (unsigned int)tmpSourceSamplePosition, nextPos = (pos >= tmpLoopEnd && isLooping ? tmpLoopStart : pos + 1);

					// Simple linear interpolation.
					float alpha = (float)(tmpSourceSamplePosition - pos), val = (input[pos] * (1.0f - alpha) + input[nextPos] * alpha);

					// Low-pass filter.
					if (tmpLowpass.active) val = tsf_voice_lowpass_process(&tmpLowpass, val);

					*outL++ += val * gainLeft;
					*outR++ += val * gainRight;

					// Next sample.
					tmpSourceSamplePosition += pitchRatio;
					if (tmpSourceSamplePosition >= tmpLoopEndDbl && isLooping) tmpSourceSamplePosition -= (tmpLoopEnd - tmpLoopStart + 1.0);
				}
				break;

			case TSF_MONO:
				while (blockSamples-- && tmpSourceSamplePosition < tmpSampleEndDbl)
				{
					unsigned int pos = (unsigned int)tmpSourceSamplePosition, nextPos = (pos >= tmpLoopEnd && isLooping ? tmpLoopStart : pos + 1);

					// Simple linear interpolation.
					float alpha = (float)(tmpSourceSamplePosition - pos), val = (input[pos] * (1.0f - alpha) + input[nextPos] * alpha);

					// Low-pass filter.
					if (tmpLowpass.active) val = tsf_voice_lowpass_process(&tmpLowpass, val);

					*outL++ += val * gainMono;

					// Next sample.
					tmpSourceSamplePosition += pitchRatio;
					if (tmpSourceSamplePosition >= tmpLoopEndDbl && isLooping) tmpSourceSamplePosition -= (tmpLoopEnd - tmpLoopStart + 1.0);
				}
				break;
		}

		if (tmpSourceSamplePosition >= tmpSampleEndDbl || v->ampenv.segment == TSF_SEGMENT_DONE)
		{
			tsf_voice_kill(v);
			return;
		}
	}

	v->sourceSamplePosition = tmpSourceSamplePosition;
	if (tmpLowpass.active || dynamicLowpass) v->lowpass = tmpLowpass;
}

TSFDEF tsf* tsf_load(struct tsf_stream* stream)
{
	tsf* res = TSF_NULL;
	struct tsf_riffchunk chunkHead;
	struct tsf_riffchunk chunkList;
	struct tsf_hydra hydra;
	void* rawBuffer = TSF_NULL;
	float* floatBuffer = TSF_NULL;
	char* vorbisBuffer = TSF_NULL; // watermelon-audio (REQ-048 S3, D1): ver tsf_decode_ogg
	tsf_u32 smplCount = 0;
	struct tsf_load_budget budget; // watermelon-audio (REQ-048 S5, D12)
	int pdtaSeen = 0; // watermelon-audio (REQ-048 S4, D6)

	if (!tsf_riffchunk_read(TSF_NULL, &chunkHead, stream) || !TSF_FourCCEquals(chunkHead.id, "sfbk"))
	{
		//if (e) *e = TSF_INVALID_NOSF2HEADER;
		return res;
	}

	tsf_budget_init(&budget, chunkHead.size);

	// Read hydra and locate sample data.
	TSF_MEMSET(&hydra, 0, sizeof(hydra));
	while (tsf_riffchunk_read(&chunkHead, &chunkList, stream))
	{
		struct tsf_riffchunk chunk;
		if (TSF_FourCCEquals(chunkList.id, "pdta"))
		{
			// watermelon-audio (REQ-048 S4, D6): un segundo `LIST pdta` reservaba los nueve chunks de nuevo y
			// pisaba los punteros del primero (fuga); un font con dos hydras no es un font.
			if (pdtaSeen) goto out_of_memory;
			pdtaSeen = 1;
			while (tsf_riffchunk_read(&chunkList, &chunk, stream))
			{
				#define HandleChunk(chunkName) (TSF_FourCCEquals(chunk.id, #chunkName) && !(chunk.size % chunkName##SizeInFile)) \
					{ \
						int num = chunk.size / chunkName##SizeInFile, i; \
						/* watermelon-audio (REQ-048 S4, D6): un chunk repetido pisaba el puntero del primero (fuga). */ \
						if (hydra.chunkName##s) goto out_of_memory; \
						hydra.chunkName##Num = num; \
						hydra.chunkName##s = (struct tsf_hydra_##chunkName*)tsf_budget_malloc(&budget, TSF_BUDGET_HYDRA, (tsf_u64)num * sizeof(struct tsf_hydra_##chunkName)); \
						if (!hydra.chunkName##s) goto out_of_memory; \
						for (i = 0; i < num; ++i) if (!tsf_hydra_read_##chunkName(&hydra.chunkName##s[i], stream)) goto out_of_memory; \
					}
				enum
				{
					phdrSizeInFile = 38, pbagSizeInFile =  4, pmodSizeInFile = 10,
					pgenSizeInFile =  4, instSizeInFile = 22, ibagSizeInFile =  4,
					imodSizeInFile = 10, igenSizeInFile =  4, shdrSizeInFile = 46
				};
				if      HandleChunk(phdr) else if HandleChunk(pbag) else if HandleChunk(pmod)
				else if HandleChunk(pgen) else if HandleChunk(inst) else if HandleChunk(ibag)
				else if HandleChunk(imod) else if HandleChunk(igen) else if HandleChunk(shdr)
				else if (!stream->skip(stream->data, chunk.size)) goto out_of_memory; // watermelon-audio (REQ-048 S4, D7)
				#undef HandleChunk
			}
		}
		else if (TSF_FourCCEquals(chunkList.id, "sdta"))
		{
			while (tsf_riffchunk_read(&chunkList, &chunk, stream))
			{
				if ((TSF_FourCCEquals(chunk.id, "smpl")
						#ifdef STB_VORBIS_INCLUDE_STB_VORBIS_H
						|| TSF_FourCCEquals(chunk.id, "smpo")
						#endif
					) && !rawBuffer && !floatBuffer && chunk.size >= sizeof(short))
				{
					if (!tsf_load_samples(&rawBuffer, &floatBuffer, &smplCount, &chunk, stream, &vorbisBuffer, &budget)) goto out_of_memory;
				}
				else if (!stream->skip(stream->data, chunk.size)) goto out_of_memory; // watermelon-audio (REQ-048 S4, D7)
			}
		}
		else if (!stream->skip(stream->data, chunkList.size)) goto out_of_memory; // watermelon-audio (REQ-048 S4, D7)
	}
	if (!hydra.phdrs || !hydra.pbags || !hydra.pmods || !hydra.pgens || !hydra.insts || !hydra.ibags || !hydra.imods || !hydra.igens || !hydra.shdrs)
	{
		//if (e) *e = TSF_INVALID_INCOMPLETE;
	}
	else if (!rawBuffer && !floatBuffer)
	{
		//if (e) *e = TSF_INVALID_NOSAMPLEDATA;
	}
	else if (!tsf_hydra_valid(&hydra))
	{
		// watermelon-audio (REQ-048 S2, AC-048.3): indices del hydra fuera de rango.
	}
	else
	{
		#ifdef STB_VORBIS_INCLUDE_STB_VORBIS_H
		if (!floatBuffer && !tsf_decode_sf3_samples(rawBuffer, &floatBuffer, &smplCount, &hydra, &vorbisBuffer, &budget)) goto out_of_memory;
		#endif
		// watermelon-audio (REQ-048 S4, D5): UN solo paso de cierre para SF2, SF3 y smpo. El render lee
		// `input[pos + 1]` al interpolar la ultima muestra (`input[fontSampleCount]`): `fontSamples` mide
		// una muestra mas, la de guarda, en cero; `fontSampleCount` NO cambia (las regiones cierran ahi).
		// Un font sin muestras (un `smpo` que decodifica 0 frames) no se carga: el render dejaba la
		// posicion en `end - 1 = -1`.
		if (smplCount == 0) goto out_of_memory;
		{
			float* guarded = (float*)tsf_budget_realloc(&budget, TSF_BUDGET_FLOATS, floatBuffer, budget.live[TSF_BUDGET_FLOATS], ((tsf_u64)smplCount + 1) * sizeof(float));
			if (!guarded) goto out_of_memory;
			floatBuffer = guarded;
			floatBuffer[smplCount] = 0.0f;
		}
		res = (tsf*)tsf_budget_malloc(&budget, TSF_BUDGET_STRUCT, sizeof(tsf));
		if (res) TSF_MEMSET(res, 0, sizeof(tsf));
		if (!res || !tsf_load_presets(res, &hydra, smplCount, &budget)) goto out_of_memory;
		res->residentBytes = budget.live[TSF_BUDGET_FLOATS] + budget.live[TSF_BUDGET_PRESETS] + budget.live[TSF_BUDGET_REGIONS] + budget.live[TSF_BUDGET_STRUCT];
		res->outSampleRate = 44100.0f;
		res->fontSamples = floatBuffer;
		floatBuffer = TSF_NULL; // don't free below
	}
	if (0)
	{
		out_of_memory:
		TSF_FREE(res);
		res = TSF_NULL;
		//if (e) *e = TSF_OUT_OF_MEMORY;
	}
	TSF_FREE(hydra.phdrs); TSF_FREE(hydra.pbags); TSF_FREE(hydra.pmods);
	TSF_FREE(hydra.pgens); TSF_FREE(hydra.insts); TSF_FREE(hydra.ibags);
	TSF_FREE(hydra.imods); TSF_FREE(hydra.igens); TSF_FREE(hydra.shdrs);
	TSF_FREE(rawBuffer);   TSF_FREE(floatBuffer);
	TSF_FREE(vorbisBuffer);
	return res;
}

TSFDEF tsf* tsf_copy(tsf* f)
{
	tsf* res;
	if (!f) return TSF_NULL;
	if (!f->refCount)
	{
		f->refCount = (int*)TSF_MALLOC(sizeof(int));
		if (!f->refCount) return TSF_NULL;
		*f->refCount = 1;
	}
	res = (tsf*)TSF_MALLOC(sizeof(tsf));
	if (!res) return TSF_NULL;
	TSF_MEMCPY(res, f, sizeof(tsf));
	res->voices = TSF_NULL;
	res->voiceNum = 0;
	res->channels = TSF_NULL;
	(*res->refCount)++;
	return res;
}

TSFDEF void tsf_close(tsf* f)
{
	if (!f) return;
	if (!f->refCount || !--(*f->refCount))
	{
		struct tsf_preset *preset = f->presets, *presetEnd = preset + f->presetNum;
		for (; preset != presetEnd; preset++) { TSF_FREE(preset->regions); TSF_FREE(preset->ranges); }
		TSF_FREE(f->presets);
		TSF_FREE(f->fontSamples);
		TSF_FREE(f->refCount);
	}
	TSF_FREE(f->channels);
	TSF_FREE(f->voices);
	TSF_FREE(f);
}

TSFDEF void tsf_reset(tsf* f)
{
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	for (; v != vEnd; v++)
		if (v->playingPreset != -1 && (v->ampenv.segment < TSF_SEGMENT_RELEASE || v->ampenv.parameters.release))
			tsf_voice_endquick(f, v);
	if (f->channels) { TSF_FREE(f->channels); f->channels = TSF_NULL; }
}

TSFDEF int tsf_get_presetindex(const tsf* f, int bank, int preset_number)
{
	const struct tsf_preset *presets;
	int i, iMax;
	for (presets = f->presets, i = 0, iMax = f->presetNum; i < iMax; i++)
		if (presets[i].preset == preset_number && presets[i].bank == bank)
			return i;
	return -1;
}

TSFDEF int tsf_get_presetcount(const tsf* f)
{
	return f->presetNum;
}

TSFDEF const char* tsf_get_presetname(const tsf* f, int preset)
{
	return (preset < 0 || preset >= f->presetNum ? TSF_NULL : f->presets[preset].presetName);
}

TSFDEF const char* tsf_bank_get_presetname(const tsf* f, int bank, int preset_number)
{
	return tsf_get_presetname(f, tsf_get_presetindex(f, bank, preset_number));
}

TSFDEF void tsf_set_output(tsf* f, enum TSFOutputMode outputmode, int samplerate, float global_gain_db)
{
	f->outputmode = outputmode;
	f->outSampleRate = (float)(samplerate >= 1 ? samplerate : 44100.0f);
	f->globalGainDB = global_gain_db;
}

TSFDEF void tsf_set_volume(tsf* f, float global_volume)
{
	f->globalGainDB = (global_volume == 1.0f ? 0 : -tsf_gainToDecibels(1.0f / global_volume));
}

TSFDEF int tsf_set_max_voices(tsf* f, int max_voices)
{
	int i = f->voiceNum;
	int newVoiceNum = (f->voiceNum > max_voices ? f->voiceNum : max_voices);
	struct tsf_voice *newVoices = (struct tsf_voice*)TSF_REALLOC(f->voices, newVoiceNum * sizeof(struct tsf_voice));
	if (!newVoices) return 0;
	f->voices = newVoices;
	f->voiceNum = f->maxVoiceNum = newVoiceNum;
	for (; i < max_voices; i++)
		f->voices[i].playingPreset = -1;
	return 1;
}

TSFDEF int tsf_note_on(tsf* f, int preset_index, int key, float vel)
{
	short midiVelocity = (short)(vel * 127);
	unsigned int voicePlayIndex;
	const struct tsf_preset* preset;
	const unsigned char *range, *rangeEnd;
	int matched = 0;

	if (preset_index < 0 || preset_index >= f->presetNum) return 1;
	if (vel <= 0.0f) { tsf_note_off(f, preset_index, key); return 1; }

	// Play all matching regions.
	voicePlayIndex = f->voicePlayIndex++;
	// MINI-063 (D1-D3): se busca en el arreglo compacto de rangos y se procesan a lo sumo TSF_MAX_REGIONS_PER_NOTE_ON regiones que
	// calzan; la cuenta sube al calzar, aunque la region no consiga voz, y el recorrido termina despues de procesar la ultima.
	preset = &f->presets[preset_index];
	for (range = preset->ranges, rangeEnd = range + 4 * (size_t)preset->regionNum; range != rangeEnd && matched != TSF_MAX_REGIONS_PER_NOTE_ON; range += 4)
	{
		struct tsf_voice *voice, *v, *vEnd; TSF_BOOL doLoop; struct tsf_region* region;
		if (key < range[0] || key > range[1] || midiVelocity < range[2] || midiVelocity > range[3]) continue;
		region = preset->regions + (range - preset->ranges) / 4;
		matched++;
		TSF_NOTE_ON_STEP(0);

		voice = TSF_NULL, v = f->voices, vEnd = v + f->voiceNum;
		if (region->group)
		{
			for (; v != vEnd; v++)
			{
				TSF_NOTE_ON_STEP(1);
				if (v->playingPreset == preset_index && v->region->group == region->group) tsf_voice_endquick(f, v);
				else if (v->playingPreset == -1 && !voice) voice = v;
			}
		}
		else for (; v != vEnd; v++) { TSF_NOTE_ON_STEP(1); if (v->playingPreset == -1) { voice = v; break; } }

		if (!voice)
		{
			if (f->maxVoiceNum)
			{
				// Voices have been pre-allocated and limited to a maximum, try to kill a voice off in its release envelope
				int bestKillReleaseSamplePos = -999999999;
				for (v = f->voices; v != vEnd; v++)
				{
					TSF_NOTE_ON_STEP(1);
					if (v->ampenv.segment == TSF_SEGMENT_RELEASE)
					{
						// We're looking for the voice furthest into its release
						int releaseSamplesDone = tsf_voice_envelope_release_samples(&v->ampenv, f->outSampleRate) - v->ampenv.samplesUntilNextSegment;
						if (releaseSamplesDone > bestKillReleaseSamplePos)
						{
							bestKillReleaseSamplePos = releaseSamplesDone;
							voice = v;
						}
					}
				}
				if (!voice)
					continue;
				tsf_voice_kill(voice);
			}
			else
			{
				// Allocate more voices so we don't need to kill one off.
				struct tsf_voice* newVoices;
				f->voiceNum += 4;
				newVoices = (struct tsf_voice*)TSF_REALLOC(f->voices, f->voiceNum * sizeof(struct tsf_voice));
				if (!newVoices) return 0;
				f->voices = newVoices;
				voice = &f->voices[f->voiceNum - 4];
				voice[1].playingPreset = voice[2].playingPreset = voice[3].playingPreset = -1;
			}
		}

		voice->region = region;
		voice->playingPreset = preset_index;
		voice->playingKey = key;
		voice->playIndex = voicePlayIndex;
		voice->heldSustain = 0;
		voice->noteGainDB = f->globalGainDB - region->attenuation - tsf_gainToDecibels(1.0f / vel);

		if (f->channels)
		{
			f->channels->setupVoice(f, voice);
		}
		else
		{
			tsf_voice_calcpitchratio(voice, 0, f->outSampleRate);
			// The SFZ spec is silent about the pan curve, but a 3dB pan law seems common. This sqrt() curve matches what Dimension LE does; Alchemy Free seems closer to sin(adjustedPan * pi/2).
			voice->panFactorLeft  = TSF_SQRTF(0.5f - region->pan);
			voice->panFactorRight = TSF_SQRTF(0.5f + region->pan);
		}

		// Offset/end.
		voice->sourceSamplePosition = region->offset;

		// Loop.
		doLoop = (region->loop_mode != TSF_LOOPMODE_NONE && region->loop_start < region->loop_end);
		voice->loopStart = (doLoop ? region->loop_start : 0);
		voice->loopEnd = (doLoop ? region->loop_end : 0);

		// Setup envelopes.
		tsf_voice_envelope_setup(&voice->ampenv, &region->ampenv, key, midiVelocity, TSF_TRUE, f->outSampleRate);
		tsf_voice_envelope_setup(&voice->modenv, &region->modenv, key, midiVelocity, TSF_FALSE, f->outSampleRate);

		// Setup lowpass filter.
		// watermelon-audio (MINI-027): los dos valores por voz arrancan como los de la region.
		voice->initialFilterFc = (float)region->initialFilterFc;
		voice->modEnvToFilterFc = (float)region->modEnvToFilterFc;
		voice->reverbSend = region->reverbSend;
		voice->chorusSend = region->chorusSend;
		tsf_voice_lowpass_set_q(&voice->lowpass, (float)region->initialFilterQ);
		voice->lowpass.z1 = voice->lowpass.z2 = 0;
		voice->lowpass.active = TSF_TRUE; // REQ-041 S1: el filtro corre siempre (clampeado a 0,45·sr)
		tsf_voice_lowpass_setup_cents(&voice->lowpass, (float)region->initialFilterFc, f->outSampleRate);

		// Setup LFO filters.
		tsf_voice_lfo_setup(&voice->modlfo, region->delayModLFO, region->freqModLFO, f->outSampleRate);
		tsf_voice_lfo_setup(&voice->viblfo, region->delayVibLFO, region->freqVibLFO, f->outSampleRate);
	}
	return 1;
}

TSFDEF int tsf_bank_note_on(tsf* f, int bank, int preset_number, int key, float vel)
{
	int preset_index = tsf_get_presetindex(f, bank, preset_number);
	if (preset_index == -1) return 0;
	return tsf_note_on(f, preset_index, key, vel);
}

TSFDEF void tsf_note_off(tsf* f, int preset_index, int key)
{
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum, *vMatchFirst = TSF_NULL, *vMatchLast = TSF_NULL;
	for (; v != vEnd; v++)
	{
		//Find the first and last entry in the voices list with matching preset, key and look up the smallest play index
		if (v->playingPreset != preset_index || v->playingKey != key || v->ampenv.segment >= TSF_SEGMENT_RELEASE) continue;
		else if (!vMatchFirst || v->playIndex < vMatchFirst->playIndex) vMatchFirst = vMatchLast = v;
		else if (v->playIndex == vMatchFirst->playIndex) vMatchLast = v;
	}
	if (!vMatchFirst) return;
	for (v = vMatchFirst; v <= vMatchLast; v++)
	{
		//Stop all voices with matching preset, key and the smallest play index which was enumerated above
		if (v != vMatchFirst && v != vMatchLast &&
			(v->playIndex != vMatchFirst->playIndex || v->playingPreset != preset_index || v->playingKey != key || v->ampenv.segment >= TSF_SEGMENT_RELEASE)) continue;
		tsf_voice_end(f, v);
	}
}

TSFDEF int tsf_bank_note_off(tsf* f, int bank, int preset_number, int key)
{
	int preset_index = tsf_get_presetindex(f, bank, preset_number);
	if (preset_index == -1) return 0;
	tsf_note_off(f, preset_index, key);
	return 1;
}

TSFDEF void tsf_note_off_all(tsf* f)
{
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	for (; v != vEnd; v++) if (v->playingPreset != -1 && v->ampenv.segment < TSF_SEGMENT_RELEASE)
		tsf_voice_end(f, v);
}

TSFDEF int tsf_active_voice_count(tsf* f)
{
	int count = 0;
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	for (; v != vEnd; v++) if (v->playingPreset != -1) count++;
	return count;
}

TSFDEF void tsf_render_short(tsf* f, short* buffer, int samples, int flag_mixing)
{
	float outputSamples[TSF_RENDER_SHORTBUFFERBLOCK];
	int channels = (f->outputmode == TSF_MONO ? 1 : 2), maxChannelSamples = TSF_RENDER_SHORTBUFFERBLOCK / channels;
	while (samples > 0)
	{
		int channelSamples = (samples > maxChannelSamples ? maxChannelSamples : samples);
		short* bufferEnd = buffer + channelSamples * channels;
		float *floatSamples = outputSamples;
		tsf_render_float(f, floatSamples, channelSamples, TSF_FALSE);
		samples -= channelSamples;

		if (flag_mixing)
			while (buffer != bufferEnd)
			{
				float v = *floatSamples++;
				int vi = *buffer + (v < -1.00004566f ? (int)-32768 : (v > 1.00001514f ? (int)32767 : (int)(v * 32767.5f)));
				*buffer++ = (vi < -32768 ? (short)-32768 : (vi > 32767 ? (short)32767 : (short)vi));
			}
		else
			while (buffer != bufferEnd)
			{
				float v = *floatSamples++;
				*buffer++ = (v < -1.00004566f ? (short)-32768 : (v > 1.00001514f ? (short)32767 : (short)(v * 32767.5f)));
			}
	}
}

TSFDEF void tsf_render_float(tsf* f, float* buffer, int samples, int flag_mixing)
{
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	if (!flag_mixing) TSF_MEMSET(buffer, 0, (f->outputmode == TSF_MONO ? 1 : 2) * sizeof(float) * samples);
	for (; v != vEnd; v++)
		if (v->playingPreset != -1)
			tsf_voice_render(f, v, buffer, samples);
}

// watermelon-audio (REQ-040): como tsf_render_float, y ademas cada voz suma su send a los dos
// buses MONO (`samples` floats cada uno; se limpian salvo flag_mixing). Cualquiera puede ser NULL.
TSFDEF void tsf_render_float_sends(tsf* f, float* buffer, float* reverbBus, float* chorusBus, int samples, int flag_mixing)
{
	if (!flag_mixing)
	{
		if (reverbBus) TSF_MEMSET(reverbBus, 0, sizeof(float) * samples);
		if (chorusBus) TSF_MEMSET(chorusBus, 0, sizeof(float) * samples);
	}
	f->sendReverbBus = reverbBus;
	f->sendChorusBus = chorusBus;
	tsf_render_float(f, buffer, samples, flag_mixing);
	f->sendReverbBus = TSF_NULL;
	f->sendChorusBus = TSF_NULL;
}

static void tsf_channel_setup_voice(tsf* f, struct tsf_voice* v)
{
	struct tsf_channel* c = &f->channels->channels[f->channels->activeChannel];
	float newpan = v->region->pan + c->panOffset;
	v->playingChannel = f->channels->activeChannel;
	v->noteGainDB += c->gainDB;
	tsf_voice_calcpitchratio(v, (c->pitchWheel == 8192 ? c->tuning : ((c->pitchWheel / 16383.0f * c->pitchRange * 2.0f) - c->pitchRange + c->tuning)), f->outSampleRate);
	if      (newpan <= -0.5f) { v->panFactorLeft = 1.0f; v->panFactorRight = 0.0f; }
	else if (newpan >=  0.5f) { v->panFactorLeft = 0.0f; v->panFactorRight = 1.0f; }
	else { v->panFactorLeft = TSF_SQRTF(0.5f - newpan); v->panFactorRight = TSF_SQRTF(0.5f + newpan); }
}

static struct tsf_channel* tsf_channel_init(tsf* f, int channel)
{
	int i;
	if (f->channels && channel < f->channels->channelNum) return &f->channels->channels[channel];
	if (!f->channels)
	{
		f->channels = (struct tsf_channels*)TSF_MALLOC(sizeof(struct tsf_channels) + sizeof(struct tsf_channel) * channel);
		if (!f->channels) return TSF_NULL;
		f->channels->setupVoice = &tsf_channel_setup_voice;
		f->channels->channelNum = 0;
		f->channels->activeChannel = 0;
	}
	else
	{
		struct tsf_channels *newChannels = (struct tsf_channels*)TSF_REALLOC(f->channels, sizeof(struct tsf_channels) + sizeof(struct tsf_channel) * channel);
		if (!newChannels) return TSF_NULL;
		f->channels = newChannels;
	}
	i = f->channels->channelNum;
	f->channels->channelNum = channel + 1;
	for (; i <= channel; i++)
	{
		struct tsf_channel* c = &f->channels->channels[i];
		c->presetIndex = c->bank = 0;
		c->pitchWheel = c->midiPan = 8192;
		c->midiVolume = c->midiExpression = 16383;
		c->midiRPN = 0xFFFF;
		c->midiData = c->sustain = 0;
		c->panOffset = 0.0f;
		c->gainDB = 0.0f;
		c->pitchRange = 2.0f;
		c->tuning = 0.0f;
	}
	return &f->channels->channels[channel];
}

static void tsf_channel_applypitch(tsf* f, int channel, struct tsf_channel* c)
{
	struct tsf_voice *v, *vEnd;
	float pitchShift = (c->pitchWheel == 8192 ? c->tuning : ((c->pitchWheel / 16383.0f * c->pitchRange * 2.0f) - c->pitchRange + c->tuning));
	for (v = f->voices, vEnd = v + f->voiceNum; v != vEnd; v++)
		if (v->playingPreset != -1 && v->playingChannel == channel)
			tsf_voice_calcpitchratio(v, pitchShift, f->outSampleRate);
}

TSFDEF int tsf_channel_set_presetindex(tsf* f, int channel, int preset_index)
{
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	c->presetIndex = (unsigned short)preset_index;
	return 1;
}

TSFDEF int tsf_channel_set_presetnumber(tsf* f, int channel, int preset_number, int flag_mididrums)
{
	int preset_index;
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	if (flag_mididrums)
	{
		preset_index = tsf_get_presetindex(f, 128 | (c->bank & 0x7FFF), preset_number);
		if (preset_index == -1) preset_index = tsf_get_presetindex(f, 128, preset_number);
		if (preset_index == -1) preset_index = tsf_get_presetindex(f, 128, 0);
		if (preset_index == -1) preset_index = tsf_get_presetindex(f, (c->bank & 0x7FFF), preset_number);
	}
	else preset_index = tsf_get_presetindex(f, (c->bank & 0x7FFF), preset_number);
	if (preset_index == -1) preset_index = tsf_get_presetindex(f, 0, preset_number);
	if (preset_index != -1)
	{
		c->presetIndex = (unsigned short)preset_index;
		return 1;
	}
	return 0;
}

TSFDEF int tsf_channel_set_bank(tsf* f, int channel, int bank)
{
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	c->bank = (unsigned short)bank;
	return 1;
}

TSFDEF int tsf_channel_set_bank_preset(tsf* f, int channel, int bank, int preset_number)
{
	int preset_index;
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	preset_index = tsf_get_presetindex(f, bank, preset_number);
	if (preset_index == -1) return 0;
	c->presetIndex = (unsigned short)preset_index;
	c->bank = (unsigned short)bank;
	return 1;
}

TSFDEF int tsf_channel_set_pan(tsf* f, int channel, float pan)
{
	struct tsf_voice *v, *vEnd;
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	for (v = f->voices, vEnd = v + f->voiceNum; v != vEnd; v++)
		if (v->playingPreset != -1 && v->playingChannel == channel)
		{
			float newpan = v->region->pan + pan - 0.5f;
			if      (newpan <= -0.5f) { v->panFactorLeft = 1.0f; v->panFactorRight = 0.0f; }
			else if (newpan >=  0.5f) { v->panFactorLeft = 0.0f; v->panFactorRight = 1.0f; }
			else { v->panFactorLeft = TSF_SQRTF(0.5f - newpan); v->panFactorRight = TSF_SQRTF(0.5f + newpan); }
		}
	c->panOffset = pan - 0.5f;
	return 1;
}

TSFDEF int tsf_channel_set_volume(tsf* f, int channel, float volume)
{
	float gainDB = tsf_gainToDecibels(volume), gainDBChange;
	struct tsf_voice *v, *vEnd;
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	if (gainDB == c->gainDB) return 1;
	for (v = f->voices, vEnd = v + f->voiceNum, gainDBChange = gainDB - c->gainDB; v != vEnd; v++)
		if (v->playingPreset != -1 && v->playingChannel == channel)
			v->noteGainDB += gainDBChange;
	c->gainDB = gainDB;
	return 1;
}

TSFDEF int tsf_channel_set_pitchwheel(tsf* f, int channel, int pitch_wheel)
{
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	if (c->pitchWheel == pitch_wheel) return 1;
	c->pitchWheel = (unsigned short)pitch_wheel;
	tsf_channel_applypitch(f, channel, c);
	return 1;
}

TSFDEF int tsf_channel_set_pitchrange(tsf* f, int channel, float pitch_range)
{
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	if (c->pitchRange == pitch_range) return 1;
	c->pitchRange = pitch_range;
	if (c->pitchWheel != 8192) tsf_channel_applypitch(f, channel, c);
	return 1;
}

TSFDEF int tsf_channel_set_tuning(tsf* f, int channel, float tuning)
{
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	if (c->tuning == tuning) return 1;
	c->tuning = tuning;
	tsf_channel_applypitch(f, channel, c);
	return 1;
}

TSFDEF int tsf_channel_set_sustain(tsf* f, int channel, int flag_sustain)
{
	struct tsf_channel *c = tsf_channel_init(f, channel);
	if (!c) return 0;
	if (!c->sustain == !flag_sustain) return 1;
	c->sustain = (unsigned short)(flag_sustain != 0);
	//Turning on sustain does no action now, just starts note_off behaving differently
	if (flag_sustain) return 1;
	//Turning off sustain, actually end voices that got a note_off and were set to heldSustain status
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	for (; v != vEnd; v++)
		if (v->playingPreset != -1 && v->playingChannel == channel && v->ampenv.segment < TSF_SEGMENT_RELEASE && v->heldSustain)
			tsf_voice_end(f, v);
	return 1;
}

TSFDEF int tsf_channel_note_on(tsf* f, int channel, int key, float vel)
{
	if (!f->channels || channel >= f->channels->channelNum) return 1;
	f->channels->activeChannel = channel;
	if (!vel)
	{
		tsf_channel_note_off(f, channel, key);
		return 1;
	}
	return tsf_note_on(f, f->channels->channels[channel].presetIndex, key, vel);
}

TSFDEF void tsf_channel_note_off(tsf* f, int channel, int key)
{
	unsigned sustain;
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum, *vMatchFirst = TSF_NULL, *vMatchLast = TSF_NULL;
	for (; v != vEnd; v++)
	{
		//Find the first and last entry in the voices list with matching channel, key and look up the smallest play index
		if (v->playingPreset == -1 || v->playingChannel != channel || v->playingKey != key || v->ampenv.segment >= TSF_SEGMENT_RELEASE || v->heldSustain) continue;
		else if (!vMatchFirst || v->playIndex < vMatchFirst->playIndex) vMatchFirst = vMatchLast = v;
		else if (v->playIndex == vMatchFirst->playIndex) vMatchLast = v;
	}
	if (!vMatchFirst) return;
	for (sustain = f->channels->channels[channel].sustain, v = vMatchFirst; v <= vMatchLast; v++)
	{
		//Stop all voices with matching channel, key and the smallest play index which was enumerated above
		if (v != vMatchFirst && v != vMatchLast &&
			(v->playIndex != vMatchFirst->playIndex || v->playingPreset == -1 || v->playingChannel != channel || v->playingKey != key || v->ampenv.segment >= TSF_SEGMENT_RELEASE)) continue;
		//Don't turn off if sustain is active, just mark as held by sustain so we don't forget it
		if (sustain)
			v->heldSustain = 1;
		else
			tsf_voice_end(f, v);
	}
}

TSFDEF void tsf_channel_note_off_all(tsf* f, int channel)
{
	//Ignore sustain channel settings, note_off_all overrides
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	for (; v != vEnd; v++)
		if (v->playingPreset != -1 && v->playingChannel == channel && v->ampenv.segment < TSF_SEGMENT_RELEASE)
			tsf_voice_end(f, v);
}

TSFDEF void tsf_channel_sounds_off_all(tsf* f, int channel)
{
	struct tsf_voice *v = f->voices, *vEnd = v + f->voiceNum;
	for (; v != vEnd; v++)
		if (v->playingPreset != -1 && v->playingChannel == channel && (v->ampenv.segment < TSF_SEGMENT_RELEASE || v->ampenv.parameters.release))
			tsf_voice_endquick(f, v);
}

TSFDEF int tsf_channel_midi_control(tsf* f, int channel, int controller, int control_value)
{
	struct tsf_channel* c = tsf_channel_init(f, channel);
	if (!c) return 0;
	switch (controller)
	{
		case   7 /*VOLUME_MSB*/      : c->midiVolume     = (unsigned short)((c->midiVolume     & 0x7F  ) | (control_value << 7)); goto TCMC_SET_VOLUME;
		case  39 /*VOLUME_LSB*/      : c->midiVolume     = (unsigned short)((c->midiVolume     & 0x3F80) |  control_value);       goto TCMC_SET_VOLUME;
		case  11 /*EXPRESSION_MSB*/  : c->midiExpression = (unsigned short)((c->midiExpression & 0x7F  ) | (control_value << 7)); goto TCMC_SET_VOLUME;
		case  43 /*EXPRESSION_LSB*/  : c->midiExpression = (unsigned short)((c->midiExpression & 0x3F80) |  control_value);       goto TCMC_SET_VOLUME;
		case  10 /*PAN_MSB*/         : c->midiPan        = (unsigned short)((c->midiPan        & 0x7F  ) | (control_value << 7)); goto TCMC_SET_PAN;
		case  42 /*PAN_LSB*/         : c->midiPan        = (unsigned short)((c->midiPan        & 0x3F80) |  control_value);       goto TCMC_SET_PAN;
		case   6 /*DATA_ENTRY_MSB*/  : c->midiData       = (unsigned short)((c->midiData       & 0x7F)   | (control_value << 7)); goto TCMC_SET_DATA;
		case  38 /*DATA_ENTRY_LSB*/  : c->midiData       = (unsigned short)((c->midiData       & 0x3F80) |  control_value);       goto TCMC_SET_DATA;
		case   0 /*BANK_SELECT_MSB*/ : c->bank = (unsigned short)(0x8000 | control_value); return 1; //bank select MSB alone acts like LSB
		case  32 /*BANK_SELECT_LSB*/ : c->bank = (unsigned short)((c->bank & 0x8000 ? ((c->bank & 0x7F) << 7) : 0) | control_value); return 1;
		case 101 /*RPN_MSB*/         : c->midiRPN = (unsigned short)(((c->midiRPN == 0xFFFF ? 0 : c->midiRPN) & 0x7F  ) | (control_value << 7)); return 1;
		case 100 /*RPN_LSB*/         : c->midiRPN = (unsigned short)(((c->midiRPN == 0xFFFF ? 0 : c->midiRPN) & 0x3F80) |  control_value); return 1;
		case  98 /*NRPN_LSB*/        : c->midiRPN = 0xFFFF; return 1;
		case  99 /*NRPN_MSB*/        : c->midiRPN = 0xFFFF; return 1;
		case  64 /*SUSTAIN*/         : tsf_channel_set_sustain(f, channel, (int)(control_value >= 64)); return 1;
		case 120 /*ALL_SOUND_OFF*/   : tsf_channel_sounds_off_all(f, channel); return 1;
		case 123 /*ALL_NOTES_OFF*/   : tsf_channel_note_off_all(f, channel);   return 1;
		case 121 /*ALL_CTRL_OFF*/    :
			c->midiVolume = c->midiExpression = 16383;
			c->midiPan = 8192;
			c->bank = 0;
			c->midiRPN = 0xFFFF;
			c->midiData = 0;
			tsf_channel_set_volume(f, channel, 1.0f);
			tsf_channel_set_pan(f, channel, 0.5f);
			tsf_channel_set_pitchrange(f, channel, 2.0f);
			tsf_channel_set_tuning(f, channel, 0);
			return 1;
	}
	return 1;
TCMC_SET_VOLUME:
	//Raising to the power of 3 seems to result in a decent sounding volume curve for MIDI
	tsf_channel_set_volume(f, channel, TSF_POWF((c->midiVolume / 16383.0f) * (c->midiExpression / 16383.0f), 3.0f));
	return 1;
TCMC_SET_PAN:
	tsf_channel_set_pan(f, channel, c->midiPan / 16383.0f);
	return 1;
TCMC_SET_DATA:
	if      (c->midiRPN == 0) tsf_channel_set_pitchrange(f, channel, (c->midiData >> 7) + 0.01f * (c->midiData & 0x7F));
	else if (c->midiRPN == 1) tsf_channel_set_tuning(f, channel, (int)c->tuning + ((float)c->midiData - 8192.0f) / 8192.0f); //fine tune
	else if (c->midiRPN == 2 && controller == 6) tsf_channel_set_tuning(f, channel, ((float)control_value - 64.0f) + (c->tuning - (int)c->tuning)); //coarse tune
	return 1;
}

TSFDEF int tsf_channel_get_preset_index(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? f->channels->channels[channel].presetIndex : 0);
}

TSFDEF int tsf_channel_get_preset_bank(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? (f->channels->channels[channel].bank & 0x7FFF) : 0);
}

TSFDEF int tsf_channel_get_preset_number(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? f->presets[f->channels->channels[channel].presetIndex].preset : 0);
}

TSFDEF float tsf_channel_get_pan(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? f->channels->channels[channel].panOffset - 0.5f : 0.5f);
}

TSFDEF float tsf_channel_get_volume(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? tsf_decibelsToGain(f->channels->channels[channel].gainDB) : 1.0f);
}

TSFDEF int tsf_channel_get_pitchwheel(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? f->channels->channels[channel].pitchWheel : 8192);
}

TSFDEF float tsf_channel_get_pitchrange(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? f->channels->channels[channel].pitchRange : 2.0f);
}

TSFDEF float tsf_channel_get_tuning(tsf* f, int channel)
{
	return (f->channels && channel < f->channels->channelNum ? f->channels->channels[channel].tuning : 0.0f);
}

#ifdef __cplusplus
}
#endif

#endif //TSF_IMPLEMENTATION
