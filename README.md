# TV Controller

Control a Samsung Tizen TV over your home Wi-Fi from Python: from the command line, from a
phone browser, or by voice. Voice control only obeys one enrolled voice.

Developed and tested against a 2026 Samsung S95H OLED on Windows 11 with Python 3.13.
Other recent Samsung TVs that use the same remote API (port 8002) should work, but have not
been tried.

## What is in here

| File | What it does |
|---|---|
| `tv_remote.py` | The remote: one-shot commands, an interactive prompt, and a phone web remote |
| `samsung_tv_finder.py` | Finds Samsung TVs on your network |
| `voice.py` | Learns a voice and recognises who is speaking |
| `voice_control.py` | Voice commands to the TV, from the enrolled voice only |
| `voice_test.py` | Records your own test phrases and scores how well each speech model hears you |
| `camera.py`, `vision.py` | Webcam capture with a live window and hot-reloaded settings |
| `tests/mock_tv.py` | A mock TV for testing without touching the real one |

`tv_remote.py` and `samsung_tv_finder.py` need nothing but the Python standard library.
Voice and camera need the packages in `requirements-dev.txt`.

## Remote control

```powershell
py samsung_tv_finder.py           # find the TV's IP address
py tv_remote.py --ip 192.168.1.50 # use that TV (your address will differ)
py tv_remote.py mute              # one command
py tv_remote.py vol+ 5            # with a repeat count
py tv_remote.py                   # interactive prompt, type help
py tv_remote.py serve             # phone remote at http://<this PC's IP>:8080
```

The first command makes the TV show an "Allow" prompt for "PC Remote". Accept it with the
TV's own remote. The pairing token is saved to `tv_config.json`, which is git-ignored:
treat it like a password.

Commands: `on power off vol+ vol- mute ch+ ch- up down left right ok back home source menu
guide play pause stop ff rew hdmi1-4 netflix youtube prime spotify appletv apps app <id>
KEY_XXX info help`.

The phone remote has no login. Anyone on your Wi-Fi can use it while `serve` is running.

## Voice control

```powershell
py -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt

.venv\Scripts\python voice.py mics                      # list microphones
.venv\Scripts\python voice.py enroll Alex --mic 1       # talk for 20 s to save your voice
.venv\Scripts\python voice_control.py --owner Alex --mic 1
```

Say "Samsung" and then the command: "Samsung mute", "Samsung volume up three",
"Samsung open YouTube", "Samsung pause", "Samsung home", "Samsung turn off".

Each sentence goes through three steps, all on your own PC:

1. Silero VAD cuts the microphone sound into sentences.
2. A speaker model (TitaNet-small) checks the sentence is the enrolled voice. If it is not,
   the sentence is dropped and never turned into text.
3. Whisper (small.en) turns it into text, which must start with "Samsung" and contain a
   known command.

The models (about 400 MB) are downloaded on first use and checked against pinned hashes.
Voiceprints are saved in `voices/`, which is git-ignored.

The speaker check is a convenience, not a security system. It was measured against a few
sample voices only, and a recording of the owner's voice would pass it.

Enroll on the microphone you will use: a voiceprint made on one microphone scores lower on
another.

## Testing without the real TV

```powershell
py tests\mock_tv.py                                   # terminal 1: the mock TV
py tv_remote.py --mock vol+ 3                         # terminal 2: any command
.venv\Scripts\python voice_control.py --mock --mic 1  # or talk to the mock
.venv\Scripts\python -m pytest -q                     # test suite (stop the manual mock first)
```

The mock imitates behaviour recorded from the real TV; its docstring lists what was recorded
and what is assumed. `--mock` uses its own config file, so the real TV's token is never
touched. `tests/mock_cert.pem` and `tests/mock_key.pem` are a throwaway self-signed pair for
the mock only, not a secret.

## Known limits

- `on` uses Wake-on-LAN, which is unreliable over Wi-Fi and has not been confirmed.
- `off` sends the power key, which is a toggle.
- The TV's certificate is self-signed, so it is not verified. Use this on your home network only.
- If your router gives the TV a new address, run the finder again.
- Two known bugs have failing tests marked `xfail` in `tests/test_tv_remote.py`: a refused
  pairing is retried once, and the first key after a dropped connection is lost.
