#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import shutil
import math
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

# --- CONFIGURATION ---
VIDEO_EXTS = {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.m4v'}
SUB_EXTS = {'.srt', '.vtt', '.ass'}
IGNORE_FOLDERS = {'.cache', 'resource', 'references', 'katex'}

# Per-component filesystem limit (NTFS and most POSIX filesystems): 255 bytes.
NAME_MAX_BYTES = 255
# Classic Windows full-path limit, used only when the parent is not an
# extended-length (\\?\) path.
WINDOWS_PATH_MAX = 260
# Hard ceiling for a single mux/copy subprocess. Stream-copy muxing is I/O
# bound and fast; this only exists to kill a genuinely hung tool.
SUBPROCESS_TIMEOUT = 3600

# --- OPTIONAL MANUAL TOOL PATHS ---
# If tools are not in PATH, set full executable paths here.
# Windows examples:
#   MKVMERGE_PATH = r"C:\Program Files\MKVToolNix\mkvmerge.exe"
#   FFMPEG_PATH   = r"C:\ffmpeg\bin\ffmpeg.exe"
MKVMERGE_PATH = r""
FFMPEG_PATH = r""

# ---------------------------------------------------------------------------
# Tree printing
# ---------------------------------------------------------------------------

def print_tree(level, text, is_last=False):
    """Print one line of the ASCII tree. Callers pass plain text only; the
    connector (├──/└──) is drawn here so it is never duplicated."""
    if level <= 0:
        print(text)
        return
    indent = "│   " * (level - 1)
    connector = "└── " if is_last else "├── "
    print(f"{indent}{connector}{text}")

# ---------------------------------------------------------------------------
# Name cleaning / filesystem-safe fitting
# ---------------------------------------------------------------------------

def clean_name(name):
    name = re.sub(r'^\s*\d+@\s*', '', name)
    name = name.replace('-', ' ').replace('_', ' ')
    name = re.sub(r'\(Part \d+\)', '', name)
    return " ".join(word.capitalize() for word in name.split())

def safe_filename(name):
    name = re.sub(r'[<>:"/\\|?*]', '', name)
    name = "".join(c for c in name if c.isprintable())
    return name.strip().strip('.')

def _byte_len(s: str) -> int:
    return len(s.encode('utf-8', 'surrogatepass'))

def _truncate_head_bytes(s: str, max_bytes: int) -> str:
    """Keep a prefix of `s` whose UTF-8 encoding fits in max_bytes."""
    if max_bytes <= 0:
        return ""
    if _byte_len(s) <= max_bytes:
        return s
    return s.encode('utf-8', 'surrogatepass')[:max_bytes].decode('utf-8', 'ignore')

def _truncate_tail_bytes(s: str, max_bytes: int) -> str:
    """Keep a suffix of `s` whose UTF-8 encoding fits in max_bytes."""
    if max_bytes <= 0:
        return ""
    if _byte_len(s) <= max_bytes:
        return s
    return s.encode('utf-8', 'surrogatepass')[-max_bytes:].decode('utf-8', 'ignore')

def fit_filename(parent: Path, stem: str, suffix: str = "") -> str:
    r"""
    Build "<stem><suffix>" guaranteed to fit on disk for files placed in
    `parent`, truncating the *stem* in the middle (preserving the suffix).

    Accounts for:
      - the 255-byte per-component limit (counts bytes, not characters, so
        accented / CJK titles do not overflow on macOS/Linux), and
      - on Windows, the 260-char full-path limit when `parent` is not an
        extended-length (\\?\) path.
    """
    leaf_budget = NAME_MAX_BYTES
    if os.name == 'nt':
        parent_str = str(parent)
        if not parent_str.startswith('\\\\?\\'):
            # reserve room for "<parent>\<leaf>" inside MAX_PATH
            win_room = WINDOWS_PATH_MAX - len(parent_str) - 1
            leaf_budget = min(leaf_budget, max(win_room, 0))

    suffix_b = _byte_len(suffix)
    stem_budget = leaf_budget - suffix_b
    if stem_budget <= 0:
        # Pathological: suffix alone exceeds the budget. Hard-truncate the lot.
        return _truncate_head_bytes(stem + suffix, leaf_budget)

    if _byte_len(stem) <= stem_budget:
        return f"{stem}{suffix}"

    ellipsis = "..."
    # Not enough room for a meaningful middle-ellipsis: just clip the head.
    if stem_budget <= len(ellipsis) + 2:
        return f"{_truncate_head_bytes(stem, stem_budget)}{suffix}"

    side = (stem_budget - len(ellipsis)) // 2
    head = _truncate_head_bytes(stem, side)
    tail = _truncate_tail_bytes(stem, side)
    return f"{head}{ellipsis}{tail}{suffix}"

def prepare_windows_path(path_obj):
    path_str = str(path_obj.resolve())
    if os.name == 'nt' and not path_str.startswith('\\\\?\\'):
        return f"\\\\?\\{path_str}"
    return path_str

def get_next_start_index(current_end):
    return math.ceil((current_end + 1) / 10) * 10

# ---------------------------------------------------------------------------
# Filesystem traversal (single walk, honouring IGNORE_FOLDERS)
# ---------------------------------------------------------------------------

def walk_files(root: Path):
    """Yield every file under `root`, pruning IGNORE_FOLDERS at every depth."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in IGNORE_FOLDERS]
        for fn in filenames:
            yield Path(dirpath) / fn

def is_asset(path: Path) -> bool:
    suffix = path.suffix.lower()
    if path.is_dir() or suffix in VIDEO_EXTS or suffix in SUB_EXTS:
        return False
    return not path.name.startswith('.')

def collect_group(group: Path):
    """Walk a group once and split its files into videos / subtitles / assets.
    Subtitles are bucketed by directory so we never glob per-video."""
    files = sorted(walk_files(group), key=lambda p: str(p).lower())
    videos, assets = [], []
    subs_by_dir: dict[Path, list[Path]] = {}
    for f in files:
        suffix = f.suffix.lower()
        if suffix in VIDEO_EXTS:
            videos.append(f)
        elif suffix in SUB_EXTS:
            subs_by_dir.setdefault(f.parent, []).append(f)
        elif is_asset(f):
            assets.append(f)
    return videos, subs_by_dir, assets

def subs_for_video(video: Path, subs_by_dir: dict[Path, list[Path]]) -> list[Path]:
    """Subtitles in the same folder whose name shares the video's stem."""
    candidates = [
        s for s in subs_by_dir.get(video.parent, [])
        if s.name.startswith(video.stem)
    ]
    candidates.sort(key=lambda p: p.name.lower())
    return candidates

# ---------------------------------------------------------------------------
# Tool resolution + muxing
# ---------------------------------------------------------------------------

def resolve_tool(manual_path: str, fallback_name: str) -> "str | None":
    """Return executable path from a configured absolute path, else PATH."""
    if manual_path:
        p = Path(manual_path)
        if p.exists() and p.is_file():
            return str(p)
    return shutil.which(fallback_name)

def run_subprocess(cmd_list: "list[str]") -> None:
    try:
        proc = subprocess.run(
            cmd_list,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=SUBPROCESS_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"Command timed out after {SUBPROCESS_TIMEOUT}s:\n{' '.join(cmd_list)}")
    if proc.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            f"{' '.join(cmd_list)}\n\n"
            f"STDOUT:\n{proc.stdout}\n\n"
            f"STDERR:\n{proc.stderr}"
        )

def mux_to_mkv_mkvmerge(src_video: Path, subs: "list[Path]", dst_mkv: Path) -> None:
    """Mux with mkvmerge (MKVToolNix). Copies streams losslessly; first external
    subtitle becomes the default track."""
    mkvmerge = resolve_tool(MKVMERGE_PATH, "mkvmerge")
    if not mkvmerge:
        raise FileNotFoundError("mkvmerge not found (manual path invalid and not in PATH)")

    dst_mkv.parent.mkdir(parents=True, exist_ok=True)

    cmd = [mkvmerge, "-o", prepare_windows_path(dst_mkv), prepare_windows_path(src_video)]
    for i, sub in enumerate(subs):
        default_flag = "yes" if i == 0 else "no"
        cmd += ["--default-track", f"0:{default_flag}", prepare_windows_path(sub)]

    run_subprocess(cmd)

def mux_to_mkv_ffmpeg(src_video: Path, subs: "list[Path]", dst_mkv: Path) -> None:
    """Mux with ffmpeg (fallback). Copies video/audio; subtitles are converted
    to SRT so WebVTT/ASS inputs cannot fail a stream-copy into MKV."""
    ffmpeg = resolve_tool(FFMPEG_PATH, "ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found (manual path invalid and not in PATH)")

    dst_mkv.parent.mkdir(parents=True, exist_ok=True)

    cmd = [ffmpeg, "-y", "-i", prepare_windows_path(src_video)]
    for s in subs:
        cmd += ["-i", prepare_windows_path(s)]

    # Map only video+audio from input0 (avoid internal-sub conflicts), then subs.
    cmd += ["-map", "0:v?", "-map", "0:a?"]
    for i in range(1, 1 + len(subs)):
        cmd += ["-map", f"{i}:0"]

    cmd += ["-c:v", "copy", "-c:a", "copy"]
    if subs:
        cmd += ["-c:s", "srt"]
        cmd += ["-disposition:s:0", "default"]
        for j in range(1, len(subs)):
            cmd += [f"-disposition:s:{j}", "0"]

    cmd += [prepare_windows_path(dst_mkv)]
    run_subprocess(cmd)

def mux_to_mkv_best(src_video: Path, subs: "list[Path]", dst_mkv: Path) -> "tuple[bool, str]":
    """Try mkvmerge, then ffmpeg. Returns (success, tool_used_or_reason)."""
    try:
        mux_to_mkv_mkvmerge(src_video, subs, dst_mkv)
        return True, "mkvmerge"
    except Exception as e_mkvmerge:
        try:
            mux_to_mkv_ffmpeg(src_video, subs, dst_mkv)
            return True, "ffmpeg"
        except Exception as e_ffmpeg:
            # Don't leave a half-written container behind.
            try:
                dst_mkv.unlink(missing_ok=True)
            except OSError:
                pass
            return False, f"mkvmerge error: {e_mkvmerge} | ffmpeg error: {e_ffmpeg}"

# ---------------------------------------------------------------------------
# Plan model
# ---------------------------------------------------------------------------

@dataclass
class EpisodeItem:
    src_video: Path
    subs: "list[Path]"
    ep_num: int
    muxing: bool
    dest_name: str                  # primary output filename (.mkv if muxing)
    fallback_video_name: str        # used if muxing fails (original container)
    sub_dest_names: "list[str]"     # sidecar sub names (no-mux or mux fallback)

@dataclass
class AssetItem:
    src: Path
    dest_name: str

@dataclass
class GroupItem:
    dest_name: str
    episodes: "list[EpisodeItem]" = field(default_factory=list)
    assets: "list[AssetItem]" = field(default_factory=list)

@dataclass
class SeasonItem:
    number: int
    dest_name: str
    groups: "list[GroupItem]" = field(default_factory=list)

@dataclass
class Plan:
    source_root: Path
    dest_root: Path
    seasons: "list[SeasonItem]" = field(default_factory=list)
    total_videos: int = 0
    videos_with_subs: int = 0
    collisions: int = 0

def _unique(used: set, name: str) -> "tuple[str, bool]":
    """Ensure `name` is unique within a directory by appending ' (n)'.
    Returns (final_name, collided)."""
    if name not in used:
        used.add(name)
        return name, False
    p = Path(name)
    stem, suffix = p.stem, p.suffix
    i = 2
    while True:
        candidate = f"{stem} ({i}){suffix}"
        if candidate not in used:
            used.add(candidate)
            return candidate, True
        i += 1

def _sub_sidecar_name(video: Path, sub: Path, prefix: str, group_path: Path) -> str:
    """Sidecar subtitle name that preserves any language tag (e.g. '.en.srt')
    so multiple subtitles for one video never collide on a bare extension."""
    extra = sub.name[len(video.stem):]            # e.g. '.en.srt' or '.srt'
    suffix = sub.suffix.lower()
    middle = extra[: len(extra) - len(sub.suffix)]  # e.g. '.en' or ''
    base = safe_filename(f"{prefix}{middle}")
    return fit_filename(group_path, base, suffix)

def build_plan(source_root: Path, is_big_course: bool, merge_subs_to_mkv: bool) -> Plan:
    """Walk the source tree exactly once and produce a complete rename/copy plan.
    Both the preview and the apply pass consume this same plan."""
    dest_root = source_root.parent / f"{source_root.name} - Plex"
    plan = Plan(source_root=source_root, dest_root=dest_root)

    if is_big_course:
        seasons = sorted(
            x for x in source_root.iterdir()
            if x.is_dir() and x.name not in IGNORE_FOLDERS
        )
    else:
        seasons = [source_root]

    for s_idx, season_src in enumerate(seasons):
        season_number = s_idx + 1
        if is_big_course:
            season_name = fit_filename(
                dest_root,
                f"Season {season_number:02d} - {safe_filename(clean_name(season_src.name))}",
            )
            groups = sorted(
                x for x in season_src.iterdir()
                if x.is_dir() and x.name not in IGNORE_FOLDERS
            )
        else:
            season_name = "Season 01"
            groups = [season_src]

        season_path = dest_root / season_name
        season_item = SeasonItem(number=season_number, dest_name=season_name)

        current_episode_start = 1
        for group_src in groups:
            videos, subs_by_dir, assets = collect_group(group_src)
            if not videos:
                continue

            start_ep = current_episode_start
            end_ep = start_ep + len(videos) - 1
            group_name = fit_filename(
                season_path,
                f"EP{start_ep:03d}-{end_ep:03d} - {safe_filename(clean_name(group_src.name))}",
            )
            group_path = season_path / group_name
            group_item = GroupItem(dest_name=group_name)

            used_in_group: set = set()
            folder_first_ep: dict[Path, int] = {}

            ep_num = start_ep
            for video in videos:
                title = safe_filename(clean_name(video.parent.name))
                subs = subs_for_video(video, subs_by_dir)
                plan.total_videos += 1
                if subs:
                    plan.videos_with_subs += 1
                folder_first_ep.setdefault(video.parent, ep_num)

                prefix = f"S{season_number:02d}E{ep_num:03d} - {title}"
                muxing = merge_subs_to_mkv and bool(subs)
                original_ext = video.suffix.lower()

                # Plain (original-container) video name is always reserved so a
                # failed mux can fall back to the correct extension cleanly.
                plain_video_name, col = _unique(used_in_group, fit_filename(group_path, prefix, original_ext))
                plan.collisions += col

                if muxing:
                    dest_name, col = _unique(used_in_group, fit_filename(group_path, prefix, ".mkv"))
                    plan.collisions += col
                else:
                    dest_name = plain_video_name
                fallback_video_name = plain_video_name

                sub_dest_names = []
                for sub in subs:
                    name, col = _unique(used_in_group, _sub_sidecar_name(video, sub, prefix, group_path))
                    plan.collisions += col
                    sub_dest_names.append(name)

                group_item.episodes.append(EpisodeItem(
                    src_video=video,
                    subs=subs,
                    ep_num=ep_num,
                    muxing=muxing,
                    dest_name=dest_name,
                    fallback_video_name=fallback_video_name,
                    sub_dest_names=sub_dest_names,
                ))
                ep_num += 1

            assets_path = group_path / "Assets"
            used_in_assets: set = set()
            for file in assets:
                ep = folder_first_ep.get(file.parent)
                asset_prefix = f"S{season_number:02d}E{ep:03d} - " if ep is not None else ""
                base = safe_filename(f"{asset_prefix}{file.stem} - {clean_name(file.parent.name)}")
                name, col = _unique(used_in_assets, fit_filename(assets_path, base, file.suffix.lower()))
                plan.collisions += col
                group_item.assets.append(AssetItem(src=file, dest_name=name))

            season_item.groups.append(group_item)
            current_episode_start = get_next_start_index(end_ep)

        if season_item.groups or not is_big_course:
            plan.seasons.append(season_item)

    return plan

# ---------------------------------------------------------------------------
# Render (preview or apply)
# ---------------------------------------------------------------------------

@dataclass
class Stats:
    copied: int = 0
    muxed: int = 0
    mux_fallback: int = 0
    subs_copied: int = 0
    assets_copied: int = 0
    failed: int = 0

def _safe_copy(src: Path, dst: Path, stats: Stats, label: str) -> bool:
    try:
        shutil.copy2(prepare_windows_path(src), prepare_windows_path(dst))
        return True
    except Exception as e:
        stats.failed += 1
        print_tree(4, f"⚠️  Failed to copy {label}: {e}", is_last=True)
        return False

def render_plan(plan: Plan, apply_changes: bool) -> Stats:
    stats = Stats()
    print_tree(0, f"📂 {plan.dest_root.name}")

    n_seasons = len(plan.seasons)
    for s_idx, season in enumerate(plan.seasons):
        print_tree(1, f"📂 {season.dest_name}", is_last=(s_idx == n_seasons - 1))
        season_path = plan.dest_root / season.dest_name

        n_groups = len(season.groups)
        for g_idx, group in enumerate(season.groups):
            print_tree(2, f"📦 {group.dest_name}", is_last=(g_idx == n_groups - 1))
            group_path = season_path / group.dest_name
            if apply_changes:
                group_path.mkdir(parents=True, exist_ok=True)

            n_eps = len(group.episodes)
            has_assets = bool(group.assets)
            for e_idx, ep in enumerate(group.episodes):
                ep_is_last = (e_idx == n_eps - 1) and not has_assets
                target_video = group_path / ep.dest_name

                if apply_changes:
                    _apply_episode(ep, group_path, target_video, stats, ep_is_last)
                else:
                    _preview_episode(ep, ep_is_last)

            if has_assets:
                assets_path = group_path / "Assets"
                print_tree(3, "📂 Assets", is_last=True)
                if apply_changes:
                    assets_path.mkdir(parents=True, exist_ok=True)
                n_assets = len(group.assets)
                for a_idx, asset in enumerate(group.assets):
                    a_is_last = a_idx == n_assets - 1
                    if apply_changes:
                        if _safe_copy(asset.src, assets_path / asset.dest_name, stats, asset.dest_name):
                            stats.assets_copied += 1
                            print_tree(4, f"🖼️  {asset.dest_name}", is_last=a_is_last)
                    else:
                        print_tree(4, f"🖼️  {asset.dest_name}", is_last=a_is_last)

    return stats

def _preview_episode(ep: EpisodeItem, ep_is_last: bool) -> None:
    if ep.muxing:
        print_tree(3, f"🎬 {ep.dest_name}  (will mux {len(ep.subs)} sub(s) into MKV; default = first found)", is_last=ep_is_last)
        print_tree(4, f"📄 default subtitle: {ep.subs[0].name}", is_last=len(ep.subs) == 1)
        for i, sub in enumerate(ep.subs[1:], start=1):
            print_tree(4, f"📄 subtitle: {sub.name}", is_last=(i == len(ep.subs) - 1))
    else:
        print_tree(3, f"🎬 {ep.dest_name}", is_last=ep_is_last and not ep.sub_dest_names)
        for i, name in enumerate(ep.sub_dest_names):
            print_tree(4, f"📄 {name}", is_last=(i == len(ep.sub_dest_names) - 1))

def _apply_episode(ep: EpisodeItem, group_path: Path, target_video: Path, stats: Stats, ep_is_last: bool) -> None:
    if ep.muxing:
        ok, tool_or_err = mux_to_mkv_best(ep.src_video, ep.subs, target_video)
        if ok:
            stats.muxed += 1
            print_tree(3, f"🎬 {ep.dest_name}  (muxed via {tool_or_err}, default sub = {ep.subs[0].name})", is_last=ep_is_last)
            return
        # Mux failed: copy video + subtitles as sidecar files instead.
        stats.mux_fallback += 1
        fallback_target = group_path / ep.fallback_video_name
        if _safe_copy(ep.src_video, fallback_target, stats, ep.fallback_video_name):
            stats.copied += 1
            print_tree(3, f"🎬 {ep.fallback_video_name}", is_last=False)
        for i, name in enumerate(ep.sub_dest_names):
            if _safe_copy(ep.subs[i], group_path / name, stats, name):
                stats.subs_copied += 1
                print_tree(4, f"📄 {name}", is_last=(i == len(ep.sub_dest_names) - 1))
        print_tree(3, f"⚠️  MKV mux failed, copied separately ({tool_or_err})", is_last=ep_is_last)
        return

    # Normal copy (no muxing).
    if _safe_copy(ep.src_video, target_video, stats, ep.dest_name):
        stats.copied += 1
        print_tree(3, f"🎬 {ep.dest_name}", is_last=ep_is_last and not ep.sub_dest_names)
    for i, name in enumerate(ep.sub_dest_names):
        if _safe_copy(ep.subs[i], group_path / name, stats, name):
            stats.subs_copied += 1
            print_tree(4, f"📄 {name}", is_last=(i == len(ep.sub_dest_names) - 1))

def print_summary(stats: Stats) -> None:
    print("\n--- SUMMARY ---")
    print(f"  Videos copied:        {stats.copied}")
    print(f"  Videos muxed to MKV:  {stats.muxed}")
    if stats.mux_fallback:
        print(f"  Mux fallbacks:        {stats.mux_fallback} (copied with sidecar subs)")
    print(f"  Subtitles copied:     {stats.subs_copied}")
    print(f"  Assets copied:        {stats.assets_copied}")
    if stats.failed:
        print(f"  ⚠️  Failed operations: {stats.failed}")

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    path_input = input("Enter course path: ").strip().strip('"').strip("'")
    source_path = Path(os.path.expanduser(os.path.expandvars(path_input)))
    if not path_input or not source_path.exists():
        raise SystemExit("Path not found.")
    if not source_path.is_dir():
        raise SystemExit("Path is not a folder.")

    is_big = input("Big Course with Seasons? [y/n]: ").lower().startswith('y')

    print("\nScanning course...")
    plan = build_plan(source_path, is_big_course=is_big, merge_subs_to_mkv=False)

    if plan.total_videos == 0:
        raise SystemExit("No video files found in the source course. Nothing to do.")

    merge = False
    if plan.videos_with_subs > 0:
        print(f"\nDetected external subtitles for {plan.videos_with_subs}/{plan.total_videos} video(s).")
        merge = input("Merge those videos into MKV with embedded subtitles? [y/n]: ").lower().startswith('y')
        if merge:
            # Rebuild so .mkv targets / mux flags are reflected in the preview.
            plan = build_plan(source_path, is_big_course=is_big, merge_subs_to_mkv=True)
    else:
        print("\nNo external subtitles detected in the source course. MKV merging will be skipped.")

    if plan.collisions:
        print(f"\n⚠️  {plan.collisions} duplicate target name(s) detected and auto-renamed with ' (n)' suffixes.")

    print("\n--- TREE PREVIEW ---")
    render_plan(plan, apply_changes=False)

    if input("\nType 'yes' to start copying: ").lower() == "yes":
        print()
        stats = render_plan(plan, apply_changes=True)
        print_summary(stats)
        print("\nDone!")
    else:
        print("Aborted. No files were changed.")
