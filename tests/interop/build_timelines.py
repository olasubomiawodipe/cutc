"""Build and verify the Phase 1A Resolve qualification timelines.

Run from the repository root, after ``tests.interop.generate_media``::

    python -m tests.interop.build_timelines [--media-dir DIR] [--output-dir DIR]

Writes one ``.otio`` per case plus ``timeline_index.json``, which lists what to expect in
Resolve. The index is written last, and only after every file has been reopened and has passed
``cutc.verify`` with its media digest checked.
"""

import argparse
import json
import shutil
import sys
from collections.abc import Sequence
from importlib.metadata import version
from pathlib import Path

from pydantic import ValidationError

from cutc.compiler import CompileError, compile_timeline, write_timeline
from cutc.verify import verify_timeline
from tests.fixtures.phase1a_media import MediaIndex
from tests.fixtures.phase1a_timelines import (
    ExpectedTimeline,
    QualificationCase,
    TimelineIndex,
    expected_timeline,
    master_manifest,
    qualification_cases,
)
from tests.interop.generate_media import DEFAULT_OUTPUT_DIR as DEFAULT_MEDIA_DIR
from tests.interop.generate_media import INDEX_NAME as MEDIA_INDEX_NAME

DEFAULT_OUTPUT_DIR = DEFAULT_MEDIA_DIR.with_name("timelines")
INDEX_NAME = "timeline_index.json"


class BuildError(RuntimeError):
    """The media is unusable or a timeline did not verify."""


def read_media_index(media_dir: Path) -> MediaIndex:
    path = media_dir / MEDIA_INDEX_NAME
    try:
        return MediaIndex.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValidationError) as error:
        raise BuildError(
            f"cannot use {path}; run python -m tests.interop.generate_media ({error})"
        ) from error


def write_verified(
    case: QualificationCase, index: MediaIndex, media_dir: Path, output_dir: Path
) -> ExpectedTimeline:
    """Compile one case, then verify the file that was written."""
    entry = next(master for master in index.masters if master.id == case.master_id)
    media = media_dir / entry.path
    if case.media_path is not None:
        media = output_dir / case.media_path
        media.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(media_dir / entry.path, media)
    manifest = master_manifest(entry, media.resolve().as_uri())
    path = output_dir / f"{case.timeline.timeline_id}.otio"
    compiled = compile_timeline(case.timeline, manifest, marker_placement=case.marker_placement)
    write_timeline(compiled, path)
    report = verify_timeline(
        path,
        case.timeline,
        manifest,
        marker_placement=case.marker_placement,
        verify_media_digest=True,
    )
    if not report.passed:
        details = "\n".join(
            f"  {finding.code} at {finding.location}: {finding.message}"
            for finding in report.findings
        )
        raise BuildError(f"{path.name} failed verification:\n{details}")
    return expected_timeline(case, entry, manifest, path.name)


def build(media_dir: Path, output_dir: Path) -> TimelineIndex:
    """Write and verify every case, then the index that vouches for them."""
    media_index = read_media_index(media_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    index_path = output_dir / INDEX_NAME
    index_path.unlink(missing_ok=True)  # A failed run must not leave a stale index behind.
    manifests = {
        entry.id: master_manifest(entry, (media_dir / entry.path).resolve().as_uri())
        for entry in media_index.masters
    }
    try:
        timelines = tuple(
            write_verified(case, media_index, media_dir, output_dir)
            for case in qualification_cases(manifests)
        )
    except KeyError as error:
        raise BuildError(f"the media index has no master {error}") from error
    except (CompileError, OSError) as error:
        raise BuildError(str(error)) from error
    index = TimelineIndex(
        schema_version=1,
        opentimelineio_version=version("opentimelineio"),
        timelines=timelines,
    )
    text = json.dumps(index.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
    index_path.write_text(text, encoding="utf-8")
    return index


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tests.interop.build_timelines",
        description="Build and verify the Phase 1A Resolve qualification timelines.",
        allow_abbrev=False,
    )
    parser.add_argument("--media-dir", type=Path, default=DEFAULT_MEDIA_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    arguments = parser.parse_args(argv)
    try:
        index = build(arguments.media_dir, arguments.output_dir)
    except BuildError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    for timeline in index.timelines:
        print(f"{timeline.path}: {timeline.record_frames} frames, verified")
    print(f"Wrote {arguments.output_dir / INDEX_NAME} ({len(index.timelines)} timelines)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
