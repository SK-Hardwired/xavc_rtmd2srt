# XAVC S video real-time meta-data parser and GPS data extractor

> **Status: archived.** This repository is read-only and no longer maintained.
> Kept as-is for reference. For gyro-based video stabilization and reading Sony telemetry
> from newer cameras (a7 IV, a7S III, a7R V, FX3, a6700, …) see
> [Gyroflow](https://github.com/gyroflow/gyroflow) and
> [telemetry-parser](https://github.com/AdrianEddy/telemetry-parser).
> The RTMD tag parser here was reverse-engineered/written by the author from the
> EBU Tech 3349 / Sony CineAlta metadata structure; kept intact.
> Prepared for archival with Hermes Agent.

Extract realtime meta-data (i.e. per-frame) from Sony XAVC S video and render it to an SRT subtitle
file. Also extracts GPS data (if the clip was shot with built-in GPS or Bluetooth-linked GPS) to a
GPX file, and raw per-frame gyro/accelerometer/OSS data to CSV (cameras that record it).

![alt text](ax700_meta_srt.jpg "Real-time shooting meta-data displayed in VLC over video")

Besides non-realtime metadata that MediaInfo or ExifTool can see, Sony cameras record real-time
metadata for every frame: ISO, F-number, shutter speed, AE mode, focus distance, etc. in the
Acquisition Metadata section (partially inherited by XAVC S from pro Sony XAVC/MXF). This tool
extracts it from the XAVC S (MP4) file and creates an SRT file next to the video; open it in VLC (or
any player) to see camera settings for every frame in real time.

![alt text](dashboard_video_example.jpg "Example of HDR-AS100V video with DashWare app using extracted GPX track")

If the file has embedded GPS data, you can extract the track to GPX — use it with GPS visualization
apps/services or with dashboard-overlay video editors (DashWare, etc.).

## Metadata supported

- ISO (N/A for most camcorders and older ILCE/RX cameras), Gain (dB)
- Aperture value (F-number), Shutter speed
- Focusing distance (ILCE models, FDR-AX700; N/A for DSC-RX models)
- Focusing mode (Manual/Autofocus), AF area mode
- Exposure mode (Auto/A/S/M), WB mode
- Capture Gamma / ColorSpace (fixed on first frame of a clip)
- recording date and time as set in the camera (`-timeonly` exports it as SRT text)
- GPS coords, timestamp, elevation, DOP, GPS fix (2d/3d), speed, course (if available)
- raw gyro/accelerometer/OSS sensor data as CSV (`-sens`; DSC-RX100M7, DSC-RX0M2, ILCE-7SM3, ILME-FX3, ZV-1 OSS …)

Not supported (no consumer camera records it): lens focal length/zoom position, detailed AF method,
WB in Kelvin, sensor readout mode, built-in ND/filter data, gamma curve formulas.

## Requirements

- Python 3.8+ (no external bit library required anymore)
- `gpxpy` (>= 1.5) — only used with `-gpx`

Install:

```bash
pip install -r requirements.txt
```

(Windows executable from 2019 and the vendored patched `gpxpy` module were removed from the repo.)

## Usage

```bash
python rtmd2srt.py D:\Video\C0035.MP4 [options]
```

Options:

| Option | Description |
|---|---|
| `-gpx` | extract per-frame GPS metadata to a GPX file (lat/lon/time/speed/DOP/fix/course) |
| `-sens` | extract raw gyro / accelerometer / OSS sensor data to CSV files |
| `-sidecar` | extract embedded XML non-realtime metadata (like the XML sidecar the camera writes) |
| `-check` | only print basic file info: camera model, fps, frame count, GPS presence |
| `-timeonly` | write SRT with only the recording date/time (camera timestamp tag `0xe304`) |
| `-muxmkv` | mux the created SRT into a new MKV file (requires `ffmpeg` in PATH) |

Output files are created next to the source clip with the same base name:
`.srt`, `.GPX`, `.XML`, `_gyro.csv`, `_accel.csv`, `_oss_data.csv`, `_sub.mkv`.
All text output is UTF-8.

Notes:
- Works with ILCE-9/7RM3/7M3/7M4/7SM3/7C, ILME-FX3, ZV-1, DSC-RX10M4, FDR-AX700, ILCE-6000/5100 etc.
  (camera list for 3072-byte RTMD blocks is inside the script). XAVC S (AVC) and XAVC-HS (HEVC) clips
  are both accepted.
- GPS GPX export works well with DashWare.
- `-sens` units: accelerometer values are in 1/1000 g (≈9800 units at rest on one axis),
  gyroscope values are raw signed 16-bit sensor units (scale differs per camera); `ts` column
  accumulates the frame duration divided by the number of sensor rows per frame.
- Press Esc (Windows) to stop early — processed data is still saved.

## References

- [EBU Tech 3349 — EBU Acquisition Technical Metadata Set](https://tech.ebu.ch/docs/tech/tech3349.pdf)
- [Appendix (pg.70) of Sony CineAlta F65 manual](https://pro.sony/s3/cms-static-content/uploadfile/00/1237493055500.pdf)

## License

This is free and unencumbered software released into the public domain — see [LICENSE](LICENSE) (Unlicense).
