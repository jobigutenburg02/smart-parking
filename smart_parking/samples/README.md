# Sample clips

Put recorded lane videos here (`.mp4`, `.m4v`, `.mov`, `.webm`, `.mkv`, `.avi`).
They appear in the app under **Clip**. Clips are ignored by git because
they can show real number plates.

For good reads the plate should be at least about 80 pixels wide while it is in
the monitoring zone.

To build a multi-car test clip with known plates from the dataset, run this from
the `smart_parking` folder:

```bash
../.venv/bin/python tools/make_test_clip.py
```

Then compare the original and current speed on your computer:

```bash
../.venv/bin/python tools/benchmark.py
```
