#!/usr/bin/env python3
"""
Voice recognition: learns who a voice belongs to, then tells who is speaking.
Runs fully on this PC (no cloud). Needs:  pip install -r requirements-dev.txt

  .venv\\Scripts\\python voice.py enroll Subham    learn a voice: talk for 20 s between the beeps
  .venv\\Scripts\\python voice.py who              listen for 4 s and say who it was
  .venv\\Scripts\\python voice.py listen           keep listening and name each speaker
  .venv\\Scripts\\python voice.py mics             list microphones (pick one with --mic N)

How it works: a neural network (NVIDIA TitaNet-small, run through sherpa-onnx) turns a
clip of speech into 192 numbers, a "voiceprint". Two clips of the same person give
voiceprints that point the same way; the score is how closely they line up (1.0 = same).
Enrolling saves the average voiceprint of several clips to voices/<name>.npy.

Use the same microphone for enrolling and recognising; a different mic lowers the score.
"""
import argparse
import glob
import hashlib
import os
import re
import sys
import time
import urllib.request

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
VOICES = os.path.join(HERE, "voices")
MODEL_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/"
             "speaker-recongition-models/nemo_en_titanet_small.onnx")
MODEL_SHA256 = "ad4a1802485d8b34c722d2a9d04249662f2ece5d28a7a039063ca22f515a789e"
RATE = 16000  # what the model expects

# Measured on 18 Nov 2026 with sherpa-onnx's sample voices (3 speakers, 2-8 s clips):
# same speaker scored 0.58 or more, different speakers 0.39 or less. 0.5 sits between.
THRESHOLD = 0.5

_extractor = None


def fetch(url, sha256):
    """Path of a model file in models/, downloaded on first use and checked against its hash."""
    path = os.path.join(HERE, "models", url.rsplit("/", 1)[1])
    if not os.path.exists(path):
        print(f"Downloading {os.path.basename(path)} (one time)...", flush=True)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        data = urllib.request.urlopen(url, timeout=300).read()
        if hashlib.sha256(data).hexdigest() != sha256:
            raise RuntimeError(f"{os.path.basename(path)}: the download is not the file this was tested with.")
        with open(path, "wb") as f:
            f.write(data)
    return path


def extractor():
    global _extractor
    if _extractor is None:
        import sherpa_onnx
        _extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
            sherpa_onnx.SpeakerEmbeddingExtractorConfig(model=fetch(MODEL_URL, MODEL_SHA256),
                                                        num_threads=2))
    return _extractor


def embed(samples):
    """Voiceprint of a clip (float32 mono at 16 kHz), as a unit-length vector."""
    stream = extractor().create_stream()
    stream.accept_waveform(RATE, samples)
    stream.input_finished()
    e = np.array(extractor().compute(stream), dtype=np.float32)
    return e / np.linalg.norm(e)


def speech_only(samples, frame=480):
    """Drop the silent parts. Returns the speech glued together (may be empty).

    shortcut: loudness only, so TV sound or a slammed door counts as speech;
    switch to a real voice detector (Silero VAD, also in sherpa-onnx) if that bites.
    """
    n = len(samples) // frame
    if n == 0:
        return samples[:0]
    frames = samples[:n * frame].reshape(n, frame)
    loud = np.sqrt((frames ** 2).mean(axis=1))
    floor = np.percentile(loud, 10)  # the room's background level
    return frames[loud > max(4 * floor, 0.005)].reshape(-1)


def best_match(voiceprint, voices, threshold=THRESHOLD):
    """voices is {name: voiceprint}. Returns (name or None, score of the closest voice)."""
    if not voices:
        return None, 0.0
    scores = {name: float(voiceprint @ ref) for name, ref in voices.items()}
    name = max(scores, key=scores.get)
    return (name if scores[name] >= threshold else None), scores[name]


def load_voices():
    return {os.path.splitext(os.path.basename(p))[0]: np.load(p)
            for p in glob.glob(os.path.join(VOICES, "*.npy"))}


def record(seconds, mic=None, beep=False):
    import sounddevice as sd
    if beep:
        import winsound
        winsound.Beep(880, 250)
    samples = sd.rec(int(seconds * RATE), samplerate=RATE, channels=1, dtype="float32", device=mic)
    sd.wait()
    if beep:
        winsound.Beep(660, 250)
    return samples[:, 0]


def mic_name(mic):
    import sounddevice as sd
    return sd.query_devices(mic, "input")["name"]


def enroll(name, samples):
    """Save the voiceprint for `name` from a recording. Returns how well the clips agree."""
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError("Use a simple name: letters, digits, - or _.")
    speech = speech_only(samples)
    if len(speech) < 8 * RATE:
        raise ValueError(f"Only {len(speech) / RATE:.1f} s of speech heard; 8 s or more is needed. "
                         "Is this the right microphone, and is it unmuted? See: voice.py mics")
    clips = [embed(c) for c in np.array_split(speech, max(3, len(speech) // (4 * RATE)))]
    voiceprint = np.mean(clips, axis=0)
    voiceprint /= np.linalg.norm(voiceprint)
    os.makedirs(VOICES, exist_ok=True)
    np.save(os.path.join(VOICES, name + ".npy"), voiceprint)
    return len(speech) / RATE, min(float(c @ voiceprint) for c in clips)


def who(samples):
    """Returns (name or None, score), or None if there was too little speech to judge."""
    speech = speech_only(samples)
    if len(speech) < 1.5 * RATE:
        return None
    return best_match(embed(speech), load_voices())


def describe(result):
    if result is None:
        return "(nobody spoke)"
    name, score = result
    return f"This is {name}  (score {score:.2f})" if name else f"Unknown voice  (closest score {score:.2f})"


def main():
    ap = argparse.ArgumentParser(description="Recognise who is speaking")
    ap.add_argument("command", choices=["enroll", "who", "listen", "mics"])
    ap.add_argument("name", nargs="?", help="whose voice this is (for enroll)")
    ap.add_argument("--mic", type=int, help="microphone number from 'voice.py mics'")
    ap.add_argument("--seconds", type=float, default=20, help="recording length for enroll")
    args = ap.parse_args()

    if args.command == "mics":
        import sounddevice as sd
        for i, d in enumerate(sd.query_devices()):
            if d["max_input_channels"] and d["hostapi"] == sd.default.hostapi:
                print(f"  {i}  {d['name']}" + ("   <- default" if i == sd.default.device[0] else ""))
        return

    if args.command == "enroll":
        if not args.name:
            sys.exit("Say whose voice it is:  voice.py enroll Subham")
        extractor()  # load the model before the beep, not during the recording
        print(f"Microphone: {mic_name(args.mic)}\nAfter the beep, talk normally for "
              f"{args.seconds:.0f} s (read anything aloud) until the second beep.", flush=True)
        try:
            seconds, agreement = enroll(args.name, record(args.seconds, args.mic, beep=True))
        except ValueError as e:
            sys.exit(f"Not saved. {e}")
        print(f"Saved voices/{args.name}.npy from {seconds:.0f} s of speech. "
              f"Clips agree with each other at {agreement:.2f} or better.")
        if agreement < THRESHOLD:
            print("Warning: that is low. There was probably other sound (TV, another voice). "
                  "Enroll again somewhere quieter.")
        return

    if not load_voices():
        sys.exit("No voices saved yet. First run:  voice.py enroll <name>")
    extractor()
    if args.command == "who":
        print(f"Microphone: {mic_name(args.mic)}\nAfter the beep, talk for 4 s.", flush=True)
        print(describe(who(record(4, args.mic, beep=True))))
        return
    print(f"Microphone: {mic_name(args.mic)}\nListening. Ctrl+C to stop.", flush=True)
    try:
        while True:
            result = who(record(3, args.mic))
            if result is not None:
                print(time.strftime("%H:%M:%S"), describe(result), flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
