"""
What the live camera window shows. Edit this file while `camera.py live` is running:
every save is picked up at once, no restart needed.
"""

# Camera settings, applied on start and on every save. Names are OpenCV's CAP_PROP_ names.
#
# Tuned on 18 Nov 2026 so the OLED TV is not blown out (OBSBOT Meet 2, 1280x720 @ 60 fps):
#   auto exposure      -> about 10% of the TV picture is pure white, detail lost
#   EXPOSURE -10       -> whites just reach the limit
#   EXPOSURE -11       -> nothing clipped, brightest point 206/255 (room left for HDR highlights)
#   EXPOSURE -12       -> TV gets dim
# EXPOSURE is the shutter time as a power of two: -11 = 1/2048 s, -10 = 1/1024 s, and so on.
# Each step down halves the light. The camera accepts -5 to -13.
# GAIN is the sensor amplification (48 is the camera's default; 20 works, 0 and 100 are refused).
# The price: the room and you go almost black. One exposure cannot hold both a bright
# OLED and a dim room. To get the normal picture back use:  CAMERA = {"AUTO_EXPOSURE": 1}
CAMERA = {"EXPOSURE": -11, "GAIN": 48}


def process(frame):
    """Gets one camera frame (BGR numpy array, 1280x720) and returns the frame to show."""
    return frame
