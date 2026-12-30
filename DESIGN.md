# cutc — V0 Design

**cutc** (Cut Compiler) turns a single-camera recording with embedded audio into verified, editable OpenTimelineIO (`.otio`) rough cuts. The models select what to keep. Python resolves those choices to source frames, checks the result and writes the timeline.

The repository, Python package and CLI are named `cutc`. Python sources live in `src/cutc/`.

## 1. Scope and deliverables

V0 supports spoken recordings from about 10 minutes through 75 minutes and beyond. Native 9:16 social video and 16:9 podcasts are both primary inputs. The target workstation is an Apple Silicon M4 with 24 GB unified memory, a 512 GB SSD, Python 3.12, FFmpeg and ffprobe.

| Mode | Successful output | Editorial policy |
| --- | --- | --- |
| `condense` | One timeline | Select a coherent narrative near a preferred duration, or clean up the recording at its natural length with `--tight`. |
| `extract` | Zero through `--max-clips` timelines | Select distinct, self-contained highlights. Return fewer than the ceiling whenever quality warrants it. Explain an empty result. |

Each accepted timeline produces one standard `.otio` referencing the high-resolution master, a verification result and, on request, a disposable review MP4. The compiler is NLE-agnostic. **DaVinci Resolve Free is the V0 qualification target.** Premiere Pro and Final Cut workflows require separate adapter and import qualification. V0 uses file interchange without a Resolve scripting API or MCP server.

V0 excludes multicamera workflows, external audio synchronization, mixed-rate timelines, pre-production direction, reference analysis, a style bible, motion graphics, automatic crops, face tracking, split-screen layouts and finished renders. The original recording stays in place. Only an explicit CFR conform may create a replacement editing master.

## 2. Public CLI

| Command | Responsibility |
| --- | --- |
| `cutc doctor` | Check the active environment and configured capabilities without running inference. |
| `cutc ingest` | Register the master, probe geometry and cadence, and inspect embedded audio. |
| `cutc transcribe` | Produce or reuse aligned words, utterances and speaker evidence. |
| `cutc condense` | Produce one coherent rough cut or natural-length cleanup. |
| `cutc extract` | Produce independently reviewed highlights up to the requested ceiling. |
| `cutc compile` | Rebuild from a saved, reviewed plan and its pinned evidence without fresh inference. |
| `cutc verify` | Reopen the exported OTIO and compare it with its resolved timeline and master. |

`condense` and `extract` run missing prerequisites automatically. A repeat compilation requires matching evidence and review artifacts. If those are missing or stale, report the prerequisite instead of silently calling a model.

| Option | Behavior |
| --- | --- |
| `--target 15m-25m` | Preferred total runtime for `condense`, including any hook. Mutually exclusive with `--tight`. |
| `--tight` | Preserve substantive content and clean up delivery at natural length. |
| `--cold-open` | Allow one 10–20 second hook in `condense`. |
| `--max-clips 5` | Hard upper bound on the number of highlights. |
| `--duration 45s-120s` | Preferred duration per highlight. |
| `--with-vision` | Opt into Gemini analysis of the 480p proxy. |
| `--preview-mp4` | Generate a source-aspect review MP4 for each accepted timeline. |
| `--aspect source` | Default. Preserve the displayed orientation and framing. |
| `--aspect 9:16` | Record portrait intent and add `REFRAME` markers only where needed. |
| `--conform-cfr` | Authorize a validated constant-frame-rate derivative during ingest. |
| `--speech-pad-ms` | Override the speech-protection margin on each side of a pause. |

The numeric flag values above illustrate usage. Duration ranges are preferences. Count ceilings, hook length, speech protection and source integrity are hard constraints.

### Preflight

`cutc doctor` checks Python 3.12, installed package versions against the supported constraints, FFmpeg and ffprobe availability and versions, OpenTimelineIO, the configured transcription stack and the configured editorial CLI. For the default providers, check WhisperX, pyannote and Codex CLI.

Check `HF_TOKEN` when gated model acquisition is required. Previously cached models should work offline. Check `GEMINI_API_KEY` only with `--with-vision`. Presence checks do not establish remote authorization. Never print credential values, download weights, run inference, spend credits or modify the environment.

Report required failures, optional warnings and disabled capabilities separately. Exit nonzero on any missing requirement for the requested profile.

## 3. Architecture and ownership

Both modes feed the same compiler through `list[ResolvedTimeline]`. All mode-specific choices, repairs and exceptions are resolved before serialization.

```mermaid
flowchart TD
    A["Master"] --> B["Ingest and validate"]
    B --> C["Local transcription"]
    B --> D["480p proxy on demand"]
    D -->|Vision enabled| E["Visual observations"]
    C --> F["Numbered story units"]
    E --> F
    F --> G["Condense or extract"]
    G --> H["Resolve boundaries and dependencies"]
    H --> I["Stitched transcript per candidate"]
    I --> J["Fresh blinded critic"]
    J -->|Repair available| G
    J -->|Accepted| K["Verified resolved timelines"]
    K --> L["Write and verify OTIO"]
    K --> M["Optional preview"]
    D --> M
```

The default path is transcript-first. It requires no proxy and incurs no Gemini spend. A preview alone never triggers vision. Editorial provider billing is independent of Gemini usage.

### Repository layout

| Path | Responsibility |
| --- | --- |
| `src/cutc/cli.py` | Commands, configuration, preflight and stage sequencing |
| `src/cutc/models.py` | Pydantic contracts, shared rational timing types and conversions |
| `src/cutc/media.py` | Probing, rotation, cadence, channel diagnostics, proxy and CFR conform |
| `src/cutc/transcribe.py` | Reconcile ASR, forced alignment, diarization and audio origins |
| `src/cutc/editorial.py` | Story units, selection, dependency closure, snapping, blinded critique and repair |
| `src/cutc/compiler.py` | Resolve frame geometry and serialize standard OTIO |
| `src/cutc/verify.py` | Independently validate ranges, exceptions, media and serialized output |
| `src/cutc/cache.py` | Recipe hashes, indexed sidecars, integrity checks and atomic publication |
| `src/cutc/preview.py` | Frame-aligned FFmpeg review output |
| `src/cutc/providers/base.py` | Narrow provider protocols and normalized responses |
| `src/cutc/providers/whisperx.py` | Local transcription and diarization adapter |
| `src/cutc/providers/codex.py` | Editorial reasoning adapter |
| `src/cutc/providers/gemini.py` | Opt-in visual evidence adapter |
| `skills/condense/SKILL.md` | Narrative mapping, cleanup, hook selection and repair |
| `skills/extract/SKILL.md` | Standalone highlight discovery, selection and repair |
| `tests/unit/` | Contracts, timing, media and constraint tests |
| `tests/integration/` | End-to-end artifact reuse, compilation and verification |
| `tests/fixtures/` | Synthetic media definitions and golden annotations |
| `tests/interop/` | Resolve Free qualification cases and expected observations |

### Provider boundary

| Protocol | Default provider | Normalized result |
| --- | --- | --- |
| `TranscriptionProvider` | WhisperX on CPU with `int8` ASR, forced alignment and `pyannote/speaker-diarization-community-1` | Words, speaker intervals, overlap and uncertainty |
| `EditorialProvider` | Codex CLI with `gpt-6.3-astra` | Structured selections or isolated critic findings |
| `VisionProvider` | Gemini API with `gemini-helium` | Optional observations grounded in a verified proxy mapping |

Provider adapters own SDK types, credentials and model-specific prompting. The compiler imports nothing from `providers/`. A local open-weight provider can replace an adapter without changing timeline construction. Run heavy local inference stages sequentially to limit peak memory.

## 4. Media ingest

### Display geometry

`media.py` records `encoded_width`, `encoded_height`, `display_width`, `display_height`, normalized display rotation, sample aspect ratio and effective display aspect ratio. Read the display matrix first, fall back to legacy rotation tags when the matrix is absent, and normalize signed angles modulo 360°. Do not apply both sources of rotation.

Use sample aspect ratio to determine the unrotated display aspect. A quarter-turn exchanges the display axes and inverts that ratio. Classify orientation from the resulting display geometry. The following cases assume square pixels.

| Encoded pixels | Rotation | Display pixels | Orientation |
| --- | ---: | --- | --- |
| 1920 × 1080 | 0° | 1920 × 1080 | Landscape |
| 1920 × 1080 | −90° | 1080 × 1920 | Portrait |
| 3840 × 2160 | 90° | 2160 × 3840 | Portrait |
| 1080 × 1920 | 0° | 1080 × 1920 | Portrait |
| 1920 × 1080 | 180° | 1920 × 1080 | Landscape |

`--aspect source` keeps native 9:16 and 16:9 framing untouched. Apply orientation exactly once across proxy creation and preview playback. Preserve the master reference in OTIO and emit no rotation, scale or crop effects. A native 9:16 source needs no portrait conversion cue. For other geometry, `--aspect 9:16` records the intended canvas and emits native `REFRAME` instructions while retaining the full image in the preview.

### Frame cadence and conform

Probe each asset with ffprobe. Preserve the reduced rational rate $p/q$, stream time base, presentation origin, source timecode, frame count and audio origin. Qualify `30/1`, `24/1` and `24000/1001` separately. Never substitute rounded decimal rates or infer cadence from a nominal stream rate alone.

Compare presentation timestamps in display order with the expected lattice $t_i=t_0+iq/p$. Check for gaps, duplicate frames in the mapping, discontinuities and cumulative phase drift.

| Classification | Policy |
| --- | --- |
| `CFR` | Verified constant cadence. Compile at the probed rate. |
| `CFR_JITTER` | Warn and proceed only with a unique one-to-one frame mapping, bounded residuals and no accumulating drift. |
| `VFR` or ambiguous | Block direct compilation. Require an explicit, successful CFR conform to proceed. |

For jitter qualification, start with the larger of one stream time-base tick and 0.1 frame, with a strict upper bound below half a frame. Validate this tolerance empirically in Phase 1A. Reject ambiguous mappings even when an individual residual fits the tolerance.

Before `--conform-cfr` creates a new master, report estimated storage. Preserve the original, record the source-to-conform mapping, verify cadence and embedded A/V synchronization, and bind downstream evidence and OTIO references to the validated derivative. Reject any analysis proxy whose frame count, origin or cadence cannot be reconciled with the active master.

### Stereo analysis

Sample multiple speech-active windows. Compare L/R correlation, RMS, relative energy and channel-specific activity. Correlation alone cannot establish a split-mic layout.

| Observation | Analysis policy |
| --- | --- |
| Highly correlated channels | Use a conventional analysis downmix. |
| Independent speech activity | Flag possible split microphones. Protect speech on either channel. |
| One nearly silent channel | Use the active channel for analysis. |
| Strong negative correlation | Avoid phase-cancelling mono summation. |
| Ambiguous stereo | Preserve channel evidence and warn. |

Channel selection affects analysis only. Preserve the original embedded stereo program in the timeline.

## 5. Project workspace and replay

Keep all generated artifacts for one recording in one project workspace. Reference the original master in place. Store one consolidated, indexed JSON sidecar per stage and recipe revision as `<stage>_<recipe_hash>.json`. Index records by stable IDs and frame ranges within the sidecar. Never create a directory per timestamp or a file per word.

| Artifact | Contents |
| --- | --- |
| `manifest_<recipe_hash>.json` | Master identity, probe data, geometry and mappings |
| `transcript_<recipe_hash>.json` | Aligned words, speakers and protected intervals |
| `story_units_<recipe_hash>.json` | Numbered units and dependencies |
| `vision_<recipe_hash>.json` | Optional visual evidence |
| `plan_<recipe_hash>.json` | Editorial proposals and selection reasons |
| `critique_<recipe_hash>.json` | Output-local findings for the reviewed candidates |
| `resolved_<recipe_hash>.json` | Exact source and record geometry |
| `verify_<recipe_hash>.json` | Verification results per deliverable |
| `proxy_<recipe_hash>.mp4` | Optional 480p review and analysis proxy |
| `frames/` | Optional flat folder of extracted keyframes referenced by the index |
| `<deliverable>.otio` | Editable master-referenced timeline |
| `<deliverable>.preview.mp4` | Optional disposable review media |

Hash the canonical stage recipe, including relevant upstream content digests, stage and schema versions, settings, tool or model revisions and applicable skill or prompt revisions. Store output integrity digests separately. Validate temporary files before atomic replacement in the same filesystem. V0 assumes one writer per project and uses neither SQLite nor lock files.

Reuse verified artifacts on matching recipes. Changing a target duration or maximum highlight count must not repeat proxy encoding, transcription, diarization or unchanged visual inference. Moving an unchanged master updates path binding and export. Changed media bytes invalidate dependent evidence. A failed or incomplete stage cannot count as a cache hit.

## 6. Data contracts and timing

### Four primary contracts

Use strict Pydantic v2 models with forbidden unknown fields, explicit schema versions, immutable nested records and revision-scoped identifiers. Validate every reference against its pinned upstream artifact. Keep optional visual evidence on story units.

| Contract | Required information |
| --- | --- |
| `MediaManifest` | Asset digest and URI, encoded and display geometry, video and audio streams, rational FPS, time base, origins, frame count, cadence, channel diagnostics and any conform or proxy mapping |
| `AlignedTranscript` | Asset identity, sample rate, audio origin, words, utterances, speaker evidence, overlap, alignment status and protected intervals |
| `EditPlanIR` | Mode, evidence digests, numbered story units, selections, dependencies, duration policy, optional hook, aspect intent and marker proposals |
| `ResolvedTimeline` | Active master, exact rate, ordered source and record intervals, selection roles, approved audio transitions, resolved markers and verification provenance |

A word retains its ID, text, original sample bounds where aligned, speaker and alignment status. A story unit carries its first and last word IDs, summary, required predecessor IDs and optional visual observations. A selection cites a unit, optional word bounds and an editorial reason. Model proposals cannot supply executable timestamps.

Each resolved clip links a selection and role to source and record in/out frames. An audio transition identifies its join and integer offsets. A marker identifies its type, record frame, duration and readable instruction.

### Authoritative coordinates

Use integer source frames for cut decisions, integer record frames for assembled positions and original audio samples for speech evidence. Label the asset and coordinate space of every grounded event. Represent intervals as half-open ranges $[a,b)$, including $a$ and excluding $b$.

For rate $p/q$ frames per second, use exact rational arithmetic until OTIO serialization. For source clip $i$ with bounds $a_i,b_i$, compute duration $d_i$, record start $r_i$ and total frame count $D$ from integer boundaries.

$$
d_i=b_i-a_i,\qquad r_i=\sum_{j<i}d_j,\qquad D=\sum_i d_i.
$$

The record interval is $[r_i,r_i+d_i)$. Add neither gaps nor transition duration to $D$. Include a permitted cold open in the sum.

Map aligned sample $s$ at analysis sample rate $S$ to time relative to the first video frame using the measured audio-origin offset $\Delta$ in seconds. Its fractional source-frame coordinate is $(\Delta+s/S)p/q$. Account for decoder or resampling offsets in this mapping. Round protected starts down and ends up for a conservative frame enclosure. Preserve the sample bounds for acoustic checks.

Every grounded transcript or visual event exposes an integer source frame or frame interval and corresponding integer millisecond values. The shared `t_ms` convention rounds each nonnegative frame boundary $f$ independently to the nearest millisecond, with exact halves rounded up.

$$
t_{\mathrm{ms}}(f)=\left\lfloor\frac{1000fq}{p}+\frac{1}{2}\right\rfloor.
$$

For example, frame 12 at $24000/1001$ maps to 500.5 ms and displays as 501 ms. Milliseconds serve inspection and indexing only. Never accumulate rounded durations or reconstruct frame geometry from milliseconds.

Preserve uncertainty on approximate observations. Leave ungrounded events explicitly unresolved. Protect uncertain speech using enclosing evidence and exclude it from automatic boundary selection. A model estimate alone cannot authorize a cut.

## 7. Editorial workflow

Exactly two user-facing Codex Skills exist, `condense` and `extract`. Both use the following process. The internal critic has a separate invocation and no user-facing skill.

### Map and select

1. Map the full transcript into numbered story units with boundaries, narrative purpose, summaries, dependencies, repetitions and retakes. The 69-minute baseline may yield roughly 80–120 units. Use hierarchical segmentation and reconcile cross-window references if context limits require it.
2. Give the planner the complete ordered unit list, durations, evidence and mode policy. Request retained IDs, optional word-level trims, reasons and any hook or marker proposals. Use full-context selection without a weighted optimizer or beam search.
3. Check IDs and chronology. Enforce transitive closure of required context, including antecedents, questions, corrections, negations and qualifications. Restore required material or reject the dependent selection. Check meaning against the source even when the stitched output reads smoothly.
4. Snap boundaries, compute actual duration in frames and build the stitched transcript from the material that will play, including the hook and any repeated words. Review each candidate independently.

### Mode policies

**Condense.** Preserve conversational chronology in the body. With `--target`, prune warm-up, tangents and repetition around the narrative thesis. With `--tight`, remove dead air, abandoned takes, false starts, immediate repetitions and excessive pauses while preserving substantive tangents, explanations and natural hesitation.

**Cold open.** Validate the body independently as monotonically increasing, positive, non-overlapping source ranges. Only `condense` with `--cold-open` may prepend one contiguous 10–20 second source interval. That leading hook alone may overlap retained body material. Count it in total runtime. Reject further hooks, body duplication and any general duplicate-range exemption.

**Extract.** Mine the original transcript for distinct, understandable setups and completed thoughts. Check each highlight for context closure and chronological, non-overlapping source ranges. Assess overlap between candidates and favor distinct material. Never pad weak candidates, truncate a thought or force a minimum count. Cold opens are disabled.

### Deterministic boundary selection

Locate the intended semantic boundary and inspect neighboring WhisperX pause intervals. Exclude protected speech, overlap and uncertain alignments on either channel. Apply the configured speech pad, then enumerate legal integer frames within the search window. Select the lowest local RMS energy, breaking ties by proximity to the intended boundary and then by earliest frame.

| Parameter | Initial calibration value |
| --- | ---: |
| Speech-protection pad | 80 ms per side |
| RMS window | 20 ms |
| Maximum local search displacement | 500 ms |
| Dead-air candidate threshold | 800 ms |
| Retained conversational pause | Approximately 250–400 ms |

A threshold identifies a candidate only. If no legal boundary exists, retain surrounding context or choose another passage. Recompute dependencies and duration after any change. The verifier guarantees zero intersections with known protected speech. Listening tests cover alignment errors that the evidence misses.

### Stateless, blinded editorial critic

For every proposed deliverable, `editorial.py` invokes a **fresh, stateless critic** before approval. The only inputs are the fixed evaluation instructions, the stitched transcript in playback order and output-local identifiers. The critic receives no original transcript, rejected passages, source timestamps, planner rationale, session history or access to project files. An in-context planner self-review cannot fulfill this step.

Return structured, output-local findings for dangling pronouns, missing setup, unanswered questions, abrupt reasoning, apparent missing qualifications and incomplete endings. The critic has no authority to change selections or coordinates. A wholly omitted caveat can be invisible to a blinded reader, so the planner's source-grounded checks remain mandatory.

Allow one bounded repair pass for findings and measured duration discrepancies. Re-resolve every changed proposal and run a new blinded critique before approval. Report unresolved hard violations and withhold the affected timeline. A coherent result outside a preferred duration may pass with an explicit warning. Preserve the critique with the reviewed revision so deterministic replay needs no inference.

## 8. Compilation, verification and preview

### OTIO backend

Build one standard timeline per accepted result. Write paired video and embedded-audio tracks using `ExternalReference` objects bound to the active master. Preserve the media's available range, source timecode and timeline origin. Convert source-relative frame indices into the correct media coordinates exactly once.

Write integer frame counts as OTIO `RationalTime` values and use the same floating-point representation of $p/q$ for every rate in a timeline. Preserve the exact numerator and denominator in provenance. Require zero frame drift after serialization and readback.

Use native OTIO timeline markers for review notes and `PUNCH_IN`, `REFRAME` and `AUDIO` cues. Include the instruction in the marker name so it survives loss of ancillary notes. Use the timeline-level attachment qualified in Phase 1A, with marker positions relative to the owning object. Clip-only markers do not meet the timeline requirement.

For qualified audio transitions, ensure that the incoming pre-roll and outgoing post-roll exist, fit the adjacent clips, contain no protected or excluded speech and do not overlap another transition on a short clip. Preserve the cut positions and total duration. Use hard video cuts throughout.

### Independent verification

`verify.py` reopens each serialized timeline and compares it with the approved `ResolvedTimeline` and manifest. Block delivery on any hard failure.

- Validate schemas, revision-bound IDs, source identity, readable master paths and available media bounds. Reject primary references to proxies.
- Check supported FPS equality, positive source ranges, body chronology, the narrow hook exemption and exact contiguous record ranges.
- Reconcile every video and audio range, the frame sum, transition handles, marker bounds and the absence of unsupported transforms.
- Verify dependency closure, protected speech, reviewed revision and output cardinality. Report soft duration deviations separately.
- Require the same normalized frame geometry, media bindings and marker positions on replay of identical inputs.

### Disposable MP4 preview

`preview.py` consumes the same verified `ResolvedTimeline` and a lazily generated 480p proxy with a verified frame mapping. Use frame-accurate video trims, concatenation and H.264/AAC review output. Prefer master audio or a suitable lossless cache for listening checks. Keep the original display framing, including for portrait-intent requests.

Audio joins use **frame-aligned hard cuts** or optional independent per-clip micro-fades. No chained FFmpeg `acrossfade` filtergraphs, transition handles, overlapping source selections or duration changes are permitted. Preserve total record frames and A/V synchronization. Only Resolve Free qualifies true crossfades.

The preview supports narrative review and benchmark listening. It offers no full-resolution delivery, grading, compositing, dynamic transforms, captions, graphics, mastering or arbitrary filter interface.

## 9. Test strategy

### Deterministic engineering

Use strict test-driven development (TDD) for deterministic compiler, timing, media, cache, editorial constraint and verification logic. Write a failing test first, implement the minimum behavior that passes, then refactor with the suite green. Every defect receives a regression test.

Use `pytest` for unit, integration and regression tests, `hypothesis` for property-based tests and strict static typing for implementation and contract consistency. Formal verification with TLA+, Lean or Z3 is outside V0.

Generate edge cases for rational rates, frame-to-millisecond rounding, interval conservation, long sequences with zero accumulated drift, rotation, protected speech, chronological assembly, hook exemptions, transition handles and serialized OTIO parity. Exercise cache reuse, stale evidence, missing masters and incomplete sidecars. Test critic isolation by checking the submitted context independently of model responses.

### Five editorial fixtures

Carve five private fixtures of roughly 1–3 minutes each from the 69-minute baseline podcast. Annotate mandatory material, acceptable boundary windows, forbidden cuts and expected editorial behavior. Evaluate stochastic output against those annotations and human listening judgments. Allow multiple valid phrasings of model findings and multiple coherent selections.

| Fixture | Source content | Regression to detect |
| --- | --- | --- |
| G01 | Warm-up leading into the real conversation | Starting too early or losing the opening premise |
| G02 | Question, answer and dependent pronoun | Missing question or antecedent |
| G03 | False start, retake and long silence | Wrong take, clipped speech or unnatural cleanup |
| G04 | Overlapping speakers and a room-tone change | Lost speech, wrong attribution or audible artifacts |
| G05 | Standalone insight inside a tangent | Missing setup, caveat or payoff in a highlight |

Use the full recording separately for long-form integration, synchronization and repeat-pass cost checks. The baseline is a 3.28 GB 1920 × 1080 H.264/BT.709 master at `30/1` with 48 kHz stereo AAC and a 161 MB 854 × 480 proxy at the same rate. Keep private media out of the repository.

## 10. Phase 1A — Resolve Free qualification

Start with hand-authored resolved timelines before integrating any provider. Record the Resolve Free build, macOS version, OTIO version and import settings. Use a fresh matching-rate project for each rate. Inspect actual imported playback as well as serialized structure.

### Synthetic frame identity

Create approximately 60 seconds of synthetic media at each of `30/1`, `24/1` and `24000/1001` with 48 kHz stereo audio. Burn in integer source frame numbers and a moving pattern. Add known flashes, synchronized audio impulses, distinguishable channels and controlled room-tone discontinuities. Include a nonzero source-timecode variant.

Apply the same source-relative intervals at all three rates.

| Clip | Source frames | Frame count | Record frames |
| --- | --- | ---: | --- |
| A | `[11, 101)` | 90 | `[0, 90)` |
| B | `[301, 451)` | 150 | `[90, 240)` |
| C | `[1101, 1221)` | 120 | `[240, 360)` |

The result must contain exactly **360 frames**. Elapsed time is 12.000 seconds at `30/1`, 15.000 seconds at `24/1` and 15.015 seconds at `24000/1001`.

| Record frame | 0 | 89 | 90 | 239 | 240 | 359 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Expected source frame | 11 | 100 | 301 | 450 | 1101 | 1220 |

### Import checks

| ID | Test | Acceptance criterion |
| --- | --- | --- |
| A01 | Master binding | All media online against the intended master. |
| A02 | Source identity | All six observed frame numbers match at every rate. |
| A03 | Runtime | Exactly 360 record frames in the reference sequence. |
| A04 | Rate | Correct timeline and source cadence without speed reinterpretation. |
| A05 | Stereo | One intended program, correct L/R identity and no doubled audio. |
| A06 | Synchronization | Flash and impulse alignment preserved throughout playback. |
| A07 | Source timecode | The nonzero-origin variant selects the same source-relative frames. |
| A08 | Point markers | Timeline-level names and record positions survive. |
| A09 | Duration marker | Start and duration survive exactly. |
| A10 | Marker attributes | Record note and color preservation separately from required names. |
| A11 | Audio transitions | Verify actual blending, offsets and unchanged geometry for each variant. |
| A12 | Cold open | A separate hook case allows only authorized repetition. Reject body overlap. |
| A13 | Long-form drift | Compare first, middle and final selections against the real podcast master. |
| A14 | Paths | Correct relinking with spaces and Unicode in filenames. |
| A15 | Orientation | Native portrait, rotated iPhone portrait and landscape display upright and uncropped, with no double rotation. |

Use separate OTIO files to test root Stack and Track marker placement. Place `REVIEW` at record frames 0 and 359, `PUNCH_IN` at 89, `REFRAME` at 90 and `AUDIO` at 240. Add a 30-frame duration marker starting at 120. Verify the selected convention produces actual timeline markers. Failure of required native marker behavior blocks qualification.

Use synthetic and representative real clips for geometry and playback checks. Confirm that minor timestamp rounding preserves one-to-one frame identity and that true variable cadence blocks direct compilation. Record any Resolve-side canvas settings required to preserve the intended display geometry.

### Audio transition experiment

Keep the video track on hard cuts. Test native OTIO `Transition` objects with `SMPTE_Dissolve` on the audio track only. Offsets are in frames. The incoming clip supplies the pre-cut handle and the outgoing clip supplies the post-cut handle.

| Variant | `in_offset` | `out_offset` | Total frames |
| --- | ---: | ---: | ---: |
| Hard-cut control | 0 | 0 | 0 |
| XF2 | 1 | 1 | 2 |
| XF3 | 1 | 2 | 3 |
| XF4 | 2 | 2 | 4 |

At every rate, test a controlled phase discontinuity, unequal room-tone levels, speech close to the join, insufficient handles and an impulse in excluded material. Inspect the imported transition, listen in Resolve and compare a lossless audio export with the hard-cut control. A successful blend reduces the controlled click, preserves frame geometry and A/V sync, and introduces no excluded speech or impulse. Unsafe handles must fall back before serialization.

Enable two-frame transitions only on safe room-tone joins after XF2 passes on the target profile. If the importer ignores or mishandles transitions, retain low-energy hard cuts, emit `AUDIO` review markers and record the unsupported capability. A passing MP4 preview cannot establish transition support.

## 11. Delivery sequence

| Phase | Exit criterion |
| --- | --- |
| 1A — Interoperability | Hand-authored OTIO passes required Resolve Free checks at all three rates. Document transition support and fallback. |
| 1B — Media and timing | Probe, geometry, cadence, stereo diagnostics and atomic sidecar reuse pass deterministic tests. |
| 1C — Speech evidence | Local alignment, overlap protection and boundary selection pass the annotated speech cases. |
| 2A — Condense | One coherent long-form timeline passes blinded critique and independent verification. |
| 2B — Preview | The optional MP4 preserves resolved video geometry, orientation, length and synchronization. |
| 3A — Extract | Each returned highlight stands alone, with zero-to-ceiling cardinality and no forced padding. |
| 3B — Optional vision | Evaluate targeted visual enrichment against the same fixtures while retaining the transcript-first default. |

The end-to-end demonstration uses the 69-minute source to produce a coherent rough cut near 20 minutes, review it as a proxy MP4 and open the same selections against the master in Resolve Free. A second run with a different duration preference must reuse unchanged media and speech evidence without repeating proxy encoding, transcription, diarization or Gemini ingestion.

Changes to frozen V0 scope require a documented decision covering motivation, acceptance criteria and effects on existing invariants.
