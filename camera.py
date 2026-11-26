#!/usr/bin/env python3
"""
Webcam access (OBSBOT Meet 2). Needs OpenCV:  pip install -r requirements-dev.txt

  .venv\\Scripts\\python camera.py        grab one frame from camera 0 -> camera_test.jpg
  .venv\\Scripts\\python camera.py 1      same, from camera index 1
  .venv\\Scripts\\python camera.py live   live window; shows vision.process(frame) and
                                        reloads vision.py every time you save it

From other code:
  from camera import open_camera, grab
"""
import importlib
import os
import sys
import traceback

import cv2


def open_camera(index=0, width=1280, height=720):
    # DirectShow opens in about a second; Windows' default backend can take 10+
    cap = cv2.VideoCapture(index, cv2.CAP_DSHOW)
    if not cap.isOpened():
        raise RuntimeError(
            f"Camera {index} didn't open. Is it plugged in, and not in use by another app "
            "(OBSBOT Center, Teams, a browser tab)? Also check Settings > Privacy & security > "
            "Camera > 'Let desktop apps access your camera'.")
    # MJPG at 60 fps: measured 59.5 fps on the OBSBOT Meet 2, against 30 without asking
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
    cap.set(cv2.CAP_PROP_FPS, 60)
    return cap


def apply_settings(cap, settings):
    """settings is a dict like {"EXPOSURE": -11, "GAIN": 48}, using OpenCV's CAP_PROP_ names."""
    for name, value in settings.items():
        if not cap.set(getattr(cv2, "CAP_PROP_" + name), value):
            print(f"The camera refused {name}={value}", flush=True)


def grab(cap, warmup=10):
    """Return one frame (BGR numpy array). The first frames are dark until auto-exposure settles."""
    for _ in range(warmup):
        ok, frame = cap.read()
    if not ok:
        raise RuntimeError("The camera opened but returned no picture.")
    return frame


def live(index=0):
    """Live window. Each frame goes through vision.process(); q, Esc or closing the window quits."""
    import vision
    cap = open_camera(index)
    win = "Camera - edit vision.py and save (q to quit)"
    cv2.namedWindow(win)
    cv2.setWindowProperty(win, cv2.WND_PROP_TOPMOST, 1)  # stay above the editor
    mtime = None  # None = vision.CAMERA not applied yet
    error = None
    print("Live camera running. Edit vision.py and save to change the picture.", flush=True)
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError("The camera stopped sending pictures.")
            try:
                now = os.path.getmtime(vision.__file__)
                if now != mtime:
                    first, mtime, error = mtime is None, now, None
                    if not first:
                        importlib.reload(vision)
                        print("vision.py reloaded", flush=True)
                    apply_settings(cap, getattr(vision, "CAMERA", {}))
                if error is None:  # after an error, show the raw picture until the next save
                    out = vision.process(frame)
                    if out is None:
                        raise TypeError("process() returned None; it must return the frame")
                    frame = out
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            if error:
                cv2.putText(frame, error[:95], (10, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                            (0, 0, 255), 2)
            cv2.imshow(win, frame)
            if cv2.waitKey(1) & 0xFF in (ord("q"), 27) \
                    or cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                break
    finally:
        # the camera keeps manual exposure after we close; hand it back on auto for other apps
        cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, 1)
        cap.release()
        cv2.destroyAllWindows()


if __name__ == "__main__":
    args = sys.argv[1:]
    index = next((int(a) for a in args if a.isdigit()), 0)
    if "live" in args:
        sys.exit(live(index))
    cap = open_camera(index)
    try:
        frame = grab(cap)
    finally:
        cap.release()
    cv2.imwrite("camera_test.jpg", frame)
    h, w = frame.shape[:2]
    print(f"Camera {index}: {w}x{h}, brightness {frame.mean():.0f}/255 -> saved camera_test.jpg")
    if frame.mean() < 5:
        print("Warning: the picture is black. Lens cover on, or the camera is asleep?")
