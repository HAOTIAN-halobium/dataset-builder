# Dataset Builder for droplet measurements

The Windows desktop application links a pressure programme to frame-level observations and droplet crossings. This source distribution includes the pressure editor, synthetic image and pressure sources, traditional image-analysis methods, recording and offline replay. The experiments used laboratory builds with physical device adapters. The source distribution omits those adapters, vendor software, model weights and experiment files. It does not operate the experimental rig. A simulation illustrates the recording structure and does not reproduce the measured droplet response.

## Start on Windows x64

Install 64-bit CPython 3.11 with the Windows launcher, Tcl/Tk, pip and venv. Open PowerShell in the source directory. Install.cmd creates a dedicated environment in the current user's local application data directory. The installer checks each wheel against [the dependency lock](../requirements/base-win-py311.txt). See [installation](../project/environment.md) for an offline wheel directory. Optional video transcoding uses separately installed FFmpeg and ffprobe with an appropriate encoder. No GPU is needed for the example.

```powershell
.\Install.cmd
.\DatasetBuilder.cmd --demo
```

Confirm **SIMULATION** before proceeding. Use a fresh output directory. In Prepare, select the synthetic inputs, assign the two simulated channels, review the setup and confirm the settings. In Live, confirm calibration and use Capture. Wait for the data point to finish before ending the session. Keep the source frames (RAW) separate from the user-interface recording (UI). For offline analysis, start the application with `--offline`, select the RAW movie and choose a new output folder. Record the frame range, scale, region of interest and algorithm profile with the result. The [walkthrough](walkthrough.md) gives the individual controls.

## Inspect a pressure programme without connecting a device

The [JSON example](../examples/simulation.json) is for the simulator. It specifies oil and water in mbar, a 10 s baseline at 60/60 and a 15 s observation at 80/65. Its durations are for demonstration. Both phases require confirmation and have video disabled. These commands inspect the draft and create a new template. They do not execute a pressure change. Choose a fresh output filename if it already exists.

```powershell
$dbPython = Join-Path $env:LOCALAPPDATA "DatasetBuilder\env-public-py311\Scripts\python.exe"
& $dbPython -I -B pressure_template_cli.py validate examples/simulation.json
& $dbPython -I -B pressure_template_cli.py build examples/simulation.json --output simulation.pressure.json
& $dbPython -I -B verify.py --standard
```

A valid draft returns `valid: true`. The standard checks include a 540-frame reference and two passes over a 360-frame synthetic movie. Consult [verification](verification.md) for the result directory.

## Read a recording

| Record | How to use it |
|---|---|
| dataset_index_v2.csv | Locate an acquisition by point_id within run_id. |
| point_metadata.json | Inspect the acquisition context and algorithm identifiers before comparing points. |
| *_droplets.csv | frame_id identifies the source frame. timestamp_monotonic_ns gives its time in nanoseconds on the run clock. Use pressure_trace_ref to locate the trace and pressure_sample_id to join the reading. |
| pressure_trace_v2.csv | Check pressure_sample_valid before using a readback. Distinguish requested pressures from measured values. |
| *RAW*.frames.csv | Match source_frame_id and timestamp_monotonic_ns to the recorded frame. |
| POINT_TXN*.json | Check the transaction history and final COMMITTED stage for an indexed point. |

Compare times within a common clock. A pressure command, the first qualifying pressure reading and the beginning of formal observation identify different events. Preserve the recorded time origin when selecting an analysis window. Keep unavailable diameter values separate from zero.

## Citation

Cite the release you used, including its version and repository tag. Machine-readable metadata are provided in [CITATION.cff](../CITATION.cff). For experimental results cite the corresponding paper and dataset separately.
