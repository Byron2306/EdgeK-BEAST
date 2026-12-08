# Deterministic vision fixtures

`test_sensorium_sight.py` generates its fixtures losslessly before encoding:

- a patterned red scene for 24/30 frames;
- a patterned green transition for 3/30 frames;
- a patterned blue ending for 3/30 frames;
- a direct still image;
- a uniform blank image; and
- an image containing adversarial visible text.

The three-scene clip is encoded locally at 10 fps with ffmpeg. Keeping the
source construction in the test makes every pixel expectation reviewable and
avoids committing opaque binary media.
