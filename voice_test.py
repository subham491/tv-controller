#!/usr/bin/env python3
"""
A test of how well the speech-to-text understands YOUR voice.

  .venv\\Scripts\\python voice_test.py record     a window shows one line at a time; say it
  .venv\\Scripts\\python voice_test.py score      how many of your recordings each model gets right

`record` saves every line you say to voice_tests/ with the words you were asked to say,
so the right answer is known. `score` then runs each speech-to-text model in models/
over those recordings and counts: commands understood, and normal sentences wrongly
taken for commands. Record once, then try as many models and fixes as needed against
the same recordings.
"""
import argparse
import glob
import json
import os
import re
import sys
import time
import wave

import numpy as np

import voice
import voice_control

TESTS = os.path.join(voice.HERE, "voice_tests")
MANIFEST = os.path.join(TESTS, "manifest.json")

COMMANDS = ["mute", "pause", "play", "volume up", "volume down", "volume up three",
            "back", "home", "open YouTube", "open Netflix", "turn off", "okay"]
# Normal talk that must NOT move the TV, some of it close to a command on purpose.
NORMAL = ["Go back and play the next one", "What time is the meeting tomorrow",
          "I will go home in the evening", "Can you pause for a second",
          "Open YouTube on my phone", "Turn the volume down on the laptop"]
# Three takes with "TV", one with "Samsung" (to see which wake word is heard better).
SCRIPT = [f"TV {c}" for c in COMMANDS] * 3 + [f"Samsung {c}" for c in COMMANDS] + NORMAL


def expected(said):
    """The command a line should produce (None for normal talk)."""
    return voice_control.parse_command(said)


def load_manifest():
    try:
        with open(MANIFEST, encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        return {}


def read_wav(path):
    with wave.open(path) as w:
        return np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768


def write_wav(path, samples):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(voice.RATE)
        w.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())


def record(mic, owner):
    import cv2
    voiceprint = voice.load_voices().get(owner)
    if voiceprint is None:
        sys.exit(f"No saved voice for {owner}. First run:  voice.py enroll {owner}")
    os.makedirs(TESTS, exist_ok=True)
    manifest = load_manifest()
    todo = [i for i in range(len(SCRIPT)) if f"take_{i:02d}.wav" not in manifest]
    if not todo:
        return print("Every line is already recorded. Delete voice_tests/ to start again.")
    voice.embed(np.zeros(voice.RATE, dtype=np.float32))  # load the model first
    win = "Voice test - say the line shown"
    cv2.namedWindow(win)
    cv2.setWindowProperty(win, cv2.WND_PROP_TOPMOST, 1)
    state = {"at": 0, "note": "Say the line once, then wait for the next one."}

    def draw():
        img = np.zeros((300, 1000, 3), dtype=np.uint8)
        if state["at"] < len(todo):
            cv2.putText(img, SCRIPT[todo[state["at"]]], (30, 130), cv2.FONT_HERSHEY_SIMPLEX, 1.5,
                        (255, 255, 255), 3)
            cv2.putText(img, f"{state['at'] + 1} of {len(todo)}", (30, 50),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.8, (160, 160, 160), 2)
        cv2.putText(img, state["note"], (30, 210), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 220, 255), 2)
        cv2.putText(img, "r = redo the previous line     Esc = stop (you can continue later)",
                    (30, 270), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (160, 160, 160), 1)
        cv2.imshow(win, img)

    def blocks():
        for block in voice_control.mic_blocks(mic):
            key = cv2.waitKey(1) & 0xFF
            if key == 27 or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                return
            if key == ord("r") and state["at"] > 0:
                state["at"] -= 1
                state["note"] = "Redo: say this line again."
                draw()
            yield block

    draw()
    for clip in voice_control.utterances(blocks()):
        if state["at"] >= len(todo):
            break
        score = float(voice.embed(clip) @ voiceprint)
        if len(clip) < 0.4 * voice.RATE or score < voice_control.THRESHOLD:
            state["note"] = f"That did not sound like {owner} (score {score:.2f}). Say it again."
        else:
            name = f"take_{todo[state['at']]:02d}.wav"
            write_wav(os.path.join(TESTS, name), clip)
            manifest[name] = SCRIPT[todo[state["at"]]]
            with open(MANIFEST, "w", encoding="utf-8") as f:
                json.dump(manifest, f, indent=1)
            print(f"{name}  {manifest[name]}  ({len(clip) / voice.RATE:.1f} s, voice {score:.2f})",
                  flush=True)
            state["at"] += 1
            state["note"] = "Got it. Next line."
        if state["at"] >= len(todo):
            break
        draw()
    cv2.destroyAllWindows()
    print(f"{len(load_manifest())} of {len(SCRIPT)} lines recorded.", flush=True)


def score(models):
    manifest = load_manifest()
    if not manifest:
        sys.exit("No recordings yet. First run:  voice_test.py record")
    clips = [(said, read_wav(os.path.join(TESTS, name))) for name, said in sorted(manifest.items())]
    for model in models:
        groups = {"TV commands": [0, 0], "Samsung commands": [0, 0], "normal talk left alone": [0, 0]}
        mistakes = []
        start = time.time()
        for said, samples in clips:
            heard = voice_control.transcribe(samples, model)
            got, want = voice_control.parse_command(heard), expected(said)
            group = ("normal talk left alone" if want is None
                     else "Samsung commands" if said.startswith("Samsung") else "TV commands")
            groups[group][0] += got == want
            groups[group][1] += 1
            if got != want:
                mistakes.append(f'    said "{said}"  heard "{heard}"  -> {got or "nothing"}')
        per_clip = (time.time() - start) / len(clips)
        print(f"\n=== {model}  ({per_clip * 1000:.0f} ms per line) ===")
        for group, (right, total) in groups.items():
            if total:
                print(f"  {group:24s} {right:2d} of {total:2d}  ({100 * right // total}%)")
        print("\n".join(mistakes) if mistakes else "    no mistakes")


def main():
    ap = argparse.ArgumentParser(description="Test how well speech-to-text understands your voice")
    ap.add_argument("command", choices=["record", "score"])
    ap.add_argument("models", nargs="*", help="models to score (default: every one in models/)")
    ap.add_argument("--mic", type=int, help="microphone number from 'voice.py mics'")
    ap.add_argument("--owner", default="Subham")
    args = ap.parse_args()
    if args.command == "record":
        return record(args.mic, args.owner)
    found = sorted(re.sub(r"-encoder\.int8\.onnx$", "", os.path.basename(p))
                   for p in glob.glob(os.path.join(voice.HERE, "models", "*-encoder.int8.onnx")))
    score(args.models or found)


if __name__ == "__main__":
    main()
