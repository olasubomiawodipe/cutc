# Phase 1A — DaVinci Resolve Free qualification runbook

This procedure shows whether DaVinci Resolve Free imports cutc's `.otio` files frame for frame. It covers the import checks in [DESIGN.md section 10](../DESIGN.md#10-phase-1a--resolve-free-qualification) and ends with a sign-off that fixes `marker_placement` and the audio transition policy for later phases.

Menu names follow the manual installed with Resolve 20.3. If your build differs, write down the label you used. Nothing here has been observed in Resolve yet: every expected value comes from the synthetic media and the approved timelines.

**Rules**

- Record what Resolve shows, not what you expect. Every failure needs a screenshot or an export.
- Never repair an imported timeline by hand. A relink, nudge or retime means that check failed.
- Save evidence in `projects/phase1a/evidence/`, which Git ignores.

## 1. Build the inputs

From the repository root, with the virtual environment active:

```sh
python -m tests.interop.generate_media    # only if projects/phase1a/media/ is missing
python -m tests.interop.build_timelines
```

The second command must end with `31 timelines`. It reopens every file and checks it with `cutc.verify`, including the media digest. If it reports an error, stop: there is nothing to qualify.

The files are in `projects/phase1a/timelines/`. `timeline_index.json` lists the expected clips, frame numbers, flashes, joins and markers for each one. The `.otio` files hold absolute media paths, so rebuild them if the repository moves.

| Files, for each rate `30-1`, `24-1` and `24000-1001` | Purpose | Checks |
| --- | --- | --- |
| `reference_landscape_<rate>` | Source timecode starts at zero | A01–A06, A15 |
| `reference_landscape-tc_<rate>` | Source timecode starts at `01:00:00:00` | A07 and the above |
| `reference_portrait_<rate>` | Native 1080 × 1920, `01:00:00:00` | A07, A15 and the above |
| `reference_portrait-rotated_<rate>` | 1920 × 1080 with −90° rotation metadata, `01:00:00:00` | A07, A15 and the above |
| `xf2_`, `xf3_`, `xf4_landscape_<rate>` | Audio dissolves at both joins | A11 |
| `markers-stack_`, `markers-track_landscape_<rate>` | The same markers on each owner | A08–A10 |
| `cold-open_landscape_<rate>` | A 300-frame hook that repeats body material | A12 |
| `relink_landscape_30-1` (30/1 only) | Spaces and Unicode in the media path | A14 |

## 2. Record the environment

| Item | Value |
| --- | --- |
| Date and tester | |
| Resolve version and build, and that it is the Free edition | |
| macOS version and Mac model | |
| OpenTimelineIO version (`opentimelineio_version` in the index) | |
| cutc commit (`git rev-parse --short HEAD`) | |

## 3. Set up and import

Create one new project per rate, named `cutc-1a-30`, `cutc-1a-24` and `cutc-1a-23976`. Do this before importing anything, because Resolve locks the timeline frame rate once the Media Pool holds media.

1. In Project Settings, set **Timeline frame rate** to `30`, `24` or `23.976`, matching the project. Never use `24` for `24000-1001`.
2. Set **Mismatched resolution files** to **Scale entire image to fit**.
3. Choose **File > Import Timeline** (Shift-Command-I) and select one `.otio` file.
4. In the **Load OTIO** window, first write down the values Resolve proposes. Then check:

| Setting | Required value |
| --- | --- |
| Timeline start timecode | Proposed value recorded, then `00:00:00:00` |
| Automatically import source clips into media pool | On |
| Ignore file extensions when matching | Off |
| Import multi-channel audio tracks as linked groups | Off |
| Set timeline resolution to | `1920 × 1080` for landscape, `1080 × 1920` for both portrait variants |
| Timeline frame rate | The project's rate |
| Use drop frame timecode | Off |

The `.otio` files carry no resolution, so the portrait size must be entered by hand. Record that as a required canvas setting. If the timeline cannot start at `00:00:00:00`, add its actual start to every record timecode below.

Record any import warning word for word.

## 4. Picture, runtime and rate (A01–A04)

Run this on every `reference_` file, 12 in total. The large number burned into the picture is the source frame, counted from zero. It ignores source timecode.

Move the playhead to each record frame by typing its timecode, then read the number.

| Record frame | Timecode at 30/1 | Timecode at 24/1 and 24000/1001 | Burned-in number |
| ---: | --- | --- | ---: |
| 0 | `00:00:00:00` | `00:00:00:00` | 11 |
| 89 | `00:00:02:29` | `00:00:03:17` | 100 |
| 90 | `00:00:03:00` | `00:00:03:18` | 301 |
| 239 | `00:00:07:29` | `00:00:09:23` | 450 |
| 240 | `00:00:08:00` | `00:00:10:00` | 1101 |
| 359 | `00:00:11:29` | `00:00:14:23` | 1220 |

| Check | Pass | Fail |
| --- | --- | --- |
| A01 Binding | Every clip is online, and its file path matches `media_uri` in the index | Any offline clip, prompt to locate media, or other file |
| A02 Identity | All six numbers match exactly | Any number is off, even by one |
| A03 Runtime | The timeline is 360 frames, with 3 clips and no gaps on V1 and A1 | Any other length, a gap or an extra clip |
| A04 Rate | Timeline and clips show the project's rate, clip speed is 100%, and stepping one frame at a time adds exactly 1 to the number within a clip | A retime, or a repeated or skipped number |

For `24000-1001`, step through record frames 90–120 one by one. The numbers must run 301–331 without a repeat or a skip. Section 6 confirms the exact rate from the exported audio.

## 5. Source timecode and orientation (A07, A15)

| Check | File | Pass | Fail |
| --- | --- | --- | --- |
| A07 Offset | `landscape-tc`, both portraits | The six numbers in section 4 are unchanged. The source timecode at record frame 0 reads `01:00:00:11` at every rate. | Media offline, numbers shifted, or the clip starts at the wrong place |
| A15 Landscape | `landscape` | Upright, with the light-gray border visible on all four edges | Cropped, scaled or rotated |
| A15 Native portrait | `portrait` | Upright in a 1080 × 1920 canvas, with the border visible on all four edges | Pillarboxed, cropped or rotated |
| A15 Rotated portrait | `portrait-rotated` | Looks the same as native portrait: upright digits, 1080 × 1920, border on all four edges | Sideways or upside-down digits (rotation ignored or applied twice), or a cropped or letterboxed picture |

If a rotated clip is wrong, record its **Image Orientation** value from Clip Attributes. Do not change it to make the check pass.

## 6. Sound and synchronization (A05, A06)

Each retained event is a one-frame white flash, with an impulse that starts at the same moment.

| Record frame | Timecode at 30/1 | Timecode at 24/1 and 24000/1001 | Source frame |
| ---: | --- | --- | ---: |
| 4 | `00:00:00:04` | `00:00:00:04` | 15 |
| 164 | `00:00:05:14` | `00:00:06:20` | 375 |
| 300 | `00:00:10:00` | `00:00:12:12` | 1161 |

In the timeline, confirm that the picture is white on exactly these frames and that each impulse starts at the left edge of its white frame. A flash or impulse anywhere else is excluded material and fails the check.

Then export the audio of each `reference_` and `xf` timeline from the Deliver page: audio only, Wave, Linear PCM, 16-bit, 48 kHz, stereo, whole timeline. Leave levels, pan and normalization untouched. Save this script as `projects/phase1a/evidence/measure.py`:

```python
import struct
import sys
import wave

path, per_frame = sys.argv[1], int(sys.argv[2])
with wave.open(path) as wav:
    assert (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) == (48000, 2, 2)
    count = wav.getnframes()
    data = struct.unpack(f"<{count * 2}h", wav.readframes(count))
sides = {"left": data[::2], "right": data[1::2]}
print(f"length: {count} samples = {count / per_frame:.3f} frames")
for name, side in sides.items():
    loud = [i for i, value in enumerate(side) if abs(value) > 20000]
    starts = [i for i in loud if i == 0 or abs(side[i - 1]) <= 20000]
    print(f"{name} impulses at frames:", [round(i / per_frame, 3) for i in starts])
    for cut in (90, 240):
        near = range((cut - 3) * per_frame, (cut + 3) * per_frame)
        print(f"{name} largest step near {cut}:", max(abs(side[i] - side[i - 1]) for i in near))
```

Run it with the samples per frame for the rate:

```sh
python projects/phase1a/evidence/measure.py export.wav 1600
```

| Rate | Samples per frame | Expected length |
| --- | ---: | ---: |
| 30/1 | 1600 | 576000 samples (12.000 s) |
| 24/1 | 2000 | 720000 samples (15.000 s) |
| 24000/1001 | 2002 | 720720 samples (15.015 s) |

| Check | Pass | Fail |
| --- | --- | --- |
| A04 Exact rate | The length matches the table. For `24000-1001` it is 720720, not 720000. | Any other length |
| A05 Stereo | One stereo A1 track. The left channel is a low 160 Hz tone and the right a higher 480 Hz tone. Reference exports show steps near 1800 at join 90 and 1500 at join 240. | Extra tracks, swapped or summed channels. Steps about twice as large mean doubled audio. |
| A06 Sync | Flashes appear on the three frames above, and both channels report impulses at `4.0, 164.0, 300.0` | A flash or impulse is missing, extra or shifted |

If a length is off by less than one frame, or every impulse shifts by the same few samples, record the exact numbers and mark the check for review.

## 7. Audio dissolves (A11)

Room tone flips polarity at both joins, so a hard cut leaves a click that a working dissolve removes. Compare each `xf` export with `reference_landscape_<rate>`.

| File | Frames before the cut | Frames after the cut | Largest step near 90 and 240 |
| --- | ---: | ---: | ---: |
| `reference_landscape` (control) | 0 | 0 | about 1800 and 1500 |
| `xf2_landscape` | 1 | 1 | below 200 |
| `xf3_landscape` | 1 | 2 | below 200 |
| `xf4_landscape` | 2 | 2 | below 200 |

A simulated linear blend gives steps of at most 75. The limit of 200 leaves room for another fade curve.

| Check | Pass | Fail |
| --- | --- | --- |
| Transition present | A crossfade appears on A1 at both joins, with the listed frames on each side | Ignored, moved, or a different length or alignment |
| Audible blend | Steps are below 200, and the click heard in the control is gone | Steps near the control's |
| Clean handles | Impulses only at `4.0, 164.0, 300.0`. Frames 103 and 298 sit just outside the widest handles. | An extra impulse near frame 90 |
| Unchanged picture | V1 has hard cuts and no transitions, the section 4 numbers hold, and the length is unchanged | Any change |

**Outcome.** If XF2 passes at all three rates, two-frame dissolves are qualified. If not, use hard cuts with `AUDIO` markers and record dissolves as unsupported. That is an accepted fallback, not a blocker, provided that hard cuts pass sections 4 and 6.

## 8. Markers (A08–A10)

Import `markers-stack` and `markers-track` for each rate. Click an empty area so that no clip is selected, then look at the timeline ruler.

| Name | Record frame | Timecode at 30/1 | Timecode at 24/1 and 24000/1001 | Duration |
| --- | ---: | --- | --- | --- |
| `REVIEW: First frame` | 0 | `00:00:00:00` | `00:00:00:00` | Point |
| `PUNCH_IN: Last frame of clip A` | 89 | `00:00:02:29` | `00:00:03:17` | Point |
| `REFRAME: First frame of clip B` | 90 | `00:00:03:00` | `00:00:03:18` | Point |
| `REVIEW: Thirty-frame passage` | 120 | `00:00:04:00` | `00:00:05:00` | 30 frames |
| `AUDIO: First frame of clip C` | 240 | `00:00:08:00` | `00:00:10:00` | Point |
| `REVIEW: Last frame` | 359 | `00:00:11:29` | `00:00:14:23` | Point |

For objective evidence, right-click the timeline in the Media Pool and choose **Timelines > Export > Timeline Markers to EDL**. Save one EDL per file. It should list timeline markers only, so a marker that is missing from it but visible on a clip was imported as a clip marker.

A point marker has zero duration in the file. Resolve may show it as one frame. Record that as displayed, and treat it as a pass if the start is exact.

| Check | Pass | Fail | `STACK` at 30 / 24 / 23.976 | `TRACK` at 30 / 24 / 23.976 |
| --- | --- | --- | --- | --- |
| Attachment | All six are timeline markers on the ruler | Missing, or attached to a clip | | |
| A08 Points | Names and frames match exactly | Truncated name or shifted frame | | |
| A09 Duration | Starts at 120 and lasts 30 frames | Collapsed or a different length | | |
| A10 Attributes | Not a pass/fail check. Record the color and any note shown. | | | |

**Decision.** Choose the placement that passes Attachment, A08 and A09 at all three rates. If both do, choose `STACK`, because the timeline root owns the markers and they do not depend on a track. If neither does, Phase 1A is blocked.

## 9. Cold open and relinking (A12, A14)

**A12.** Import `cold-open_landscape_<rate>` at every rate. It must have 4 clips and 660 frames.

| Record frame | 0 | 299 | 300 | 389 | 390 | 539 | 540 | 659 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Burned-in number | 1101 | 1400 | 11 | 100 | 301 | 450 | 1101 | 1220 |

Flashes belong at record frames 60, 304, 464 and 600. Only the hook may repeat body material. Automated tests cover the other half of A12, that an overlapping body is rejected.

**A14.** Import `relink_landscape_30-1` into the 30/1 project. Its media is `relink é test/landscape master é.mov`, inside the timelines folder. It must come online without a prompt and pass section 4. A clip that links to `landscape_30-1.mov` instead fails, even though the picture is identical.

## 10. Sign-off

Enter Pass, Fail or Review, and link the evidence.

| Check | 30/1 | 24/1 | 24000/1001 | Evidence and notes |
| --- | --- | --- | --- | --- |
| A01 Master binding | | | | |
| A02 Source identity | | | | |
| A03 Runtime | | | | |
| A04 Rate | | | | |
| A05 Stereo | | | | |
| A06 Synchronization | | | | |
| A07 Source timecode | | | | |
| A08 Point markers | | | | |
| A09 Duration marker | | | | |
| A10 Marker attributes (record only) | | | | |
| A11 Audio transitions: XF2 | | | | |
| A11 Audio transitions: XF3 | | | | |
| A11 Audio transitions: XF4 | | | | |
| A12 Cold open | | | | |
| A14 Paths | | n/a | n/a | |
| A15 Landscape | | | | |
| A15 Native portrait | | | | |
| A15 Rotated portrait | | | | |

The synthetic files cannot settle these DESIGN.md items. Give each a result or an explicit deferral:

| Item | Needs | Result or deferral |
| --- | --- | --- |
| A13 Long-form drift | First, middle and final selections from the real podcast master | |
| Representative real clips, including iPhone portrait | Camera originals | |
| Speech close to a dissolve | A recording with speech near a join | |
| Timestamp jitter tolerance | A source with bounded jitter | |

| Decision | Value |
| --- | --- |
| `marker_placement` | `STACK` / `TRACK` |
| Audio transitions | XF2 qualified / hard cuts only |
| Required import and canvas settings | |
| Open blockers | None / list |

Phase 1A passes when A01–A09, A12, A14 and A15 pass at every listed rate, A11 passes or its fallback is recorded, every deferral is accepted, and there are no open blockers. Do not start Phase 1B before then.

| Result | Name | Date |
| --- | --- | --- |
| Pass / Blocked | | |
