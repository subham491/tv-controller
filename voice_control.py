#!/usr/bin/env python3
"""
Voice control for the TV. Only the owner's voice works; everyone else is ignored.

  py tests\\mock_tv.py                               terminal 1: the mock TV
  .venv\\Scripts\\python voice_control.py --mock     terminal 2: talk to the mock TV
  .venv\\Scripts\\python voice_control.py            talk to the real TV

Say "Samsung" and then the command:
  "Samsung mute"   "Samsung volume up"   "Samsung volume down 3"   "Samsung pause"
  "Samsung play"   "Samsung home"   "Samsung back"   "Samsung open YouTube"
  "Samsung open Netflix"   "Samsung turn off"

Each spoken sentence goes through three steps:
  1. Silero VAD cuts the microphone sound into sentences at the pauses.
  2. voice.py checks the sentence is the owner's voice. If not, it stops here and the
     words are never turned into text.
  3. Whisper (small.en) turns it into text; the text must start with "Samsung" and
     contain a known command, which is sent through tv_remote.py.

The owner's voice must be enrolled first:  voice.py enroll Subham
"""
import argparse
import os
import re
import sys
import time

import numpy as np

import tv_remote
import voice

# The Whisper speech-to-text model in use. `voice_test.py score` compares every model
# found in models/ on your own recordings; put the winner's name here.
#
# Scored on Subham's own recordings, 18 Nov 2026 (BlackShark headset):
#              "Samsung ..." lines right   "TV ..." lines right   the word "TV" heard
#   small.en          12 of 12                  15 of 36               16 of 36
#   base.en            8 of 12                   3 of 36                5 of 36
#   tiny.en            6 of 12                   2 of 36
# So: small.en, and say "Samsung", not "TV". "TV" is too short a sound; it comes out as
# "if you", "to be", "give you". Normal sentences were left alone 6 of 6 by every model.
ASR = "small.en"
ASR_SHA256 = {  # only these are downloaded automatically
    "small.en": {
        "encoder.int8.onnx": "8bdac288f369aa94ee2194059238c465ed82ea9d47ee8fa4a8c0a891873e462f",
        "decoder.int8.onnx": "710ccf890e10f3faa15f51ec346081a2723c9f3adb6e4da81c6573a5a6f877fb",
        "tokens.txt": "306cd27f03c1a714eca7108e03d66b7dc042abe8c258b44c199a7ed9838dd930",
    },
}
VAD = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx",
       "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6")

# How sure the voice check must be that it is the owner (0 to 1).
# Measured 18 Nov 2026 against Subham's voiceprint on the BlackShark headset:
#   Subham, two-word commands ("TV mute", under 1 s): 0.45 and 0.50
#   Subham, longer sentences:                          0.72 to 0.89
#   six other voices, 280 clips of 0.7 to 3 s:          0.22 at most
# Short commands carry little voice, so they score lower; 0.35 sits between the groups.
# The others were sample recordings, not people in this room on this microphone, so
# raise it if someone else ever gets through, lower it if you get ignored too often.
THRESHOLD = 0.35

# What you say -> the tv_remote.py command. The longest phrase found wins,
# so "volume up" beats "up". Some entries are mishearings taken from Subham's own
# recordings: "pass"/"paused" for "pause", "volume of" for "volume up",
# "volume town" for "volume down" (and "tree" for "three" in NUMBERS).
PHRASES = {
    "volume up": "vol+", "volume of": "vol+", "louder": "vol+",
    "volume down": "vol-", "volume town": "vol-", "quieter": "vol-",
    "quitter": "vol-", "quite": "vol-",  # "quieter" on the real TV, 26 Nov: never heard right
    "mute": "mute", "unmute": "mute", "mule": "mute",
    "turn off": "off", "switch off": "off", "power off": "off", "off": "off",
    "turn on": "on", "switch on": "on", "power on": "on",
    "channel up": "ch+", "channel down": "ch-",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "ok": "ok", "okay": "ok", "select": "ok", "enter": "ok",
    "back": "back", "home": "home", "menu": "menu", "source": "source",
    "play": "play", "pause": "pause", "paused": "pause", "pass": "pause", "stop": "stop",
    "boss": "pause", "bars": "pause",  # "pause" in the live rounds of 18 and 26 Nov
    "youtube": "youtube", "you tube": "youtube", "netflix": "netflix",
    "prime": "prime", "apple tv": "appletv",
}
NUMBERS = {w: i for i, w in enumerate(
    "one two three four five six seven eight nine ten".split(), start=1)}
NUMBERS["tree"] = 3

# A command must start with one of these. "Samsung" is the one to use (see the scores
# above); "TV" still works on the occasions it is heard correctly.
WAKE = ("samsung", "tv")

_recognizers = {}


def parse_command(text):
    """'TV, volume up 3.' -> 'vol+ 3'. None if it isn't addressed to the TV or isn't a command."""
    clean = re.sub(r"[^a-z0-9]+", " ", text.lower())
    words = re.sub(r"\bt v\b", "tv", clean).split()  # "T.V." arrives as "t v"
    # "TV ..." or "Hey TV ..."; anything else is just talking
    at = next((i for i, w in enumerate(words[:2]) if w in WAKE), None)
    if at is None:
        return None
    rest = " ".join(words[at + 1:])
    found = [p for p in PHRASES if re.search(rf"\b{p}\b", rest)]
    if not found:
        return None
    command = PHRASES[max(found, key=len)]
    count = next((int(w) if w.isdigit() else NUMBERS[w]
                  for w in rest.split() if w.isdigit() or w in NUMBERS), 1)
    return f"{command} {count}" if count > 1 else command


def recognizer(name=ASR):
    """The Whisper model called `name`, from models/<name>-encoder.int8.onnx and friends."""
    if name not in _recognizers:
        import sherpa_onnx
        url = f"https://huggingface.co/csukuangfj/sherpa-onnx-whisper-{name}/resolve/main/{name}-"

        def path(part):
            local = os.path.join(voice.HERE, "models", f"{name}-{part}")
            return local if os.path.exists(local) else voice.fetch(url + part, ASR_SHA256[name][part])
        _recognizers[name] = sherpa_onnx.OfflineRecognizer.from_whisper(
            encoder=path("encoder.int8.onnx"), decoder=path("decoder.int8.onnx"),
            tokens=path("tokens.txt"), num_threads=4)
    return _recognizers[name]


def transcribe(samples, name=ASR):
    stream = recognizer(name).create_stream()
    stream.accept_waveform(voice.RATE, samples)
    recognizer(name).decode_stream(stream)
    return stream.result.text.strip()


def handle(samples, tv, owner, voiceprint, threshold=THRESHOLD):
    """One spoken sentence in, one line saying what was done with it out (None = too short)."""
    if len(samples) < 0.4 * voice.RATE:
        return None
    score = float(voice.embed(samples) @ voiceprint)
    if score < threshold:
        return f"not {owner} (score {score:.2f}) - ignored"
    text = transcribe(samples)
    # commands said without a pause arrive as one sentence: "Samsung mute, Samsung pause."
    parts = re.split(r"(?i)(?=\bsamsung\b)", text)
    commands = [c for c in map(parse_command, parts) if c]
    if not commands:
        return f'{owner} ({score:.2f}) said "{text}" - not a TV command'
    done = ", ".join(tv_remote.run_command(tv, c) for c in commands)
    return f'{owner} ({score:.2f}) said "{text}" -> {done}'


def utterances(blocks):
    """Cut a stream of 512-sample blocks (float32, 16 kHz) into spoken sentences."""
    import sherpa_onnx
    cfg = sherpa_onnx.VadModelConfig()
    cfg.silero_vad.model = voice.fetch(*VAD)
    cfg.silero_vad.min_silence_duration = 0.4  # a pause this long ends the sentence
    cfg.sample_rate = voice.RATE
    vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)
    for block in blocks:
        vad.accept_waveform(block)
        while not vad.empty():
            yield np.array(vad.front.samples, dtype=np.float32)
            vad.pop()
    vad.flush()
    while not vad.empty():
        yield np.array(vad.front.samples, dtype=np.float32)
        vad.pop()


def mic_blocks(mic=None):
    import queue
    import sounddevice as sd
    # A callback, not stream.read(): while a command is being handled nobody reads the
    # microphone, and Windows keeps only 0.2 s of unread sound without reporting the loss.
    # The command spoken next lost its beginning (measured 18 Nov 2026).
    blocks = queue.Queue()
    with sd.InputStream(samplerate=voice.RATE, channels=1, dtype="float32", device=mic,
                        blocksize=512,
                        callback=lambda data, frames, when, status: blocks.put(data[:, 0].copy())):
        while True:
            yield blocks.get()


def main():
    ap = argparse.ArgumentParser(description="Control the TV by voice (owner's voice only)")
    ap.add_argument("--mock", action="store_true", help="talk to the mock TV, not the real one")
    ap.add_argument("--ip", help="TV IP address (default: the saved one)")
    ap.add_argument("--mic", type=int, help="microphone number from 'voice.py mics'")
    ap.add_argument("--owner", default="Subham", help="the enrolled voice allowed to command the TV")
    args = ap.parse_args()

    voiceprint = voice.load_voices().get(args.owner)
    if voiceprint is None:
        sys.exit(f"No saved voice for {args.owner}. First run:  voice.py enroll {args.owner}")
    tv = tv_remote.open_tv(args.ip, args.mock)
    silence = np.zeros(voice.RATE, dtype=np.float32)
    voice.embed(silence), transcribe(silence)  # load both models before listening
    print(f"{'MOCK TV' if args.mock else 'REAL TV'} at {tv.ip} | microphone: {voice.mic_name(args.mic)}\n"
          f"Only {args.owner}'s voice works. Say \"Samsung mute\", \"Samsung volume up 3\"... "
          "Ctrl+C to stop.",
          flush=True)
    try:
        for clip in utterances(mic_blocks(args.mic)):
            try:
                line = handle(clip, tv, args.owner, voiceprint)
            except Exception as e:  # TV unreachable, pairing refused...
                line = f"TV error: {e}"
            if line:
                print(time.strftime("%H:%M:%S"), line, flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        if tv.ws:
            tv.ws.close()


if __name__ == "__main__":
    main()
