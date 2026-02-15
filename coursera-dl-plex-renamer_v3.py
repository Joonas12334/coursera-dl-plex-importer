#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import os
import re
import shutil
import math
import subprocess
from pathlib import Path

# --- CONFIGURATION ---
VIDEO_EXTS = {'.mp4', '.mkv', '.mov', '.avi', '.webm', '.m4v'}
SUB_EXTS = {'.srt', '.vtt', '.ass'}
IGNORE_FOLDERS = {'.cache', 'resource', 'references', 'katex'}

# --- OPTIONAL MANUAL TOOL PATHS ---
# If tools are not in PATH, set full executable paths here.
# Windows examples:
#   MKVMERGE_PATH = r"C:\Program Files\MKVToolNix\mkvmerge.exe"
#   FFMPEG_PATH   = r"C:\ffmpeg\bin\ffmpeg.exe"
MKVMERGE_PATH = r"C:\Program Files\MKVToolNix\mkvmerge.exe"
FFMPEG_PATH = r""

def print_tree(level, text, is_last=False):
    indent = "│   " * (level - 1)
    if level > 0:
        connector = "└── " if is_last else "├── "
        print(f"{indent}{connector}{text}")
    else:
        print(text)

def clean_name(name):
    name = re.sub(r'^\s*\d+@\s*', '', name)
    name = name.replace('-', ' ').replace('_', ' ')
    name = re.sub(r'\(Part \d+\)', '', name)
    return " ".join(word.capitalize() for word in name.split())

def safe_filename(name):
    name = re.sub(r'[<>:"/\\|?*]', '', name)
    name = "".join(c for c in name if c.isprintable())
    return name.strip().strip('.')

def truncate_middle(filename, max_length=220):
    if len(filename) <= max_length:
        return filename
    p = Path(filename)
    stem, suffix = p.stem, p.suffix
    available_len = max_length - len(suffix) - 3
    if available_len < 1:
        return filename[:max_length]
    half = available_len // 2
    return f"{stem[:half]}...{stem[-half:]}{suffix}"

def prepare_windows_path(path_obj):
    path_str = str(path_obj.resolve())
    if os.name == 'nt' and not path_str.startswith('\\\\?\\'):
        return f"\\\\?\\{path_str}"
    return path_str

def get_next_start_index(current_end):
    return math.ceil((current_end + 1) / 10) * 10

def is_asset(path: Path):
    if path.is_dir() or path.suffix.lower() in VIDEO_EXTS or path.suffix.lower() in SUB_EXTS:
        return False
    return not path.name.startswith('.')

def resolve_tool(manual_path: str, fallback_name: str) -> str | None:
    """
    Returns executable path from:
    1) manually provided absolute path (if exists)
    2) system PATH lookup
    """
    if manual_path:
        p = Path(manual_path)
        if p.exists() and p.is_file():
            return str(p)
    return shutil.which(fallback_name)

def run_subprocess(cmd_list: list[str]) -> None:
    proc = subprocess.run(cmd_list, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            "Command failed:\n"
            f"{' '.join(cmd_list)}\n\n"
            f"STDOUT:\n{proc.stdout}\n\n"
            f"STDERR:\n{proc.stderr}"
        )

def detect_subtitles_for_video(video_path: Path) -> list[Path]:
    """
    Detect subtitle files that match the video stem in the same folder.
    Example: video.mp4 -> video.srt, video.en.srt, etc.
    """
    subs = []
    parent = video_path.parent
    for sub_file in parent.glob(f"{video_path.stem}*"):
        if sub_file.is_file() and sub_file.suffix.lower() in SUB_EXTS:
            subs.append(sub_file)
    subs.sort(key=lambda p: p.name.lower())
    return subs

def mux_to_mkv_mkvmerge(src_video: Path, subs: list[Path], dst_mkv: Path) -> None:
    """
    Mux using mkvmerge (MKVToolNix). Copies streams without re-encoding.
    Sets the FIRST found external subtitle as default, others not default.
    """
    mkvmerge = resolve_tool(MKVMERGE_PATH, "mkvmerge")
    if not mkvmerge:
        raise FileNotFoundError("mkvmerge not found (manual path invalid and not in PATH)")

    dst_mkv.parent.mkdir(parents=True, exist_ok=True)

    cmd = [mkvmerge, "-o", str(dst_mkv), str(src_video)]
    for i, sub in enumerate(subs):
        default_flag = "yes" if i == 0 else "no"
        cmd += ["--default-track", f"0:{default_flag}", str(sub)]

    run_subprocess(cmd)

def mux_to_mkv_ffmpeg(src_video: Path, subs: list[Path], dst_mkv: Path) -> None:
    """
    Mux using ffmpeg. Copies video/audio. Embeds external subtitle files.
    Sets the FIRST found external subtitle as default, others not default.
    """
    ffmpeg = resolve_tool(FFMPEG_PATH, "ffmpeg")
    if not ffmpeg:
        raise FileNotFoundError("ffmpeg not found (manual path invalid and not in PATH)")

    dst_mkv.parent.mkdir(parents=True, exist_ok=True)

    cmd = [ffmpeg, "-y", "-i", str(src_video)]
    for s in subs:
        cmd += ["-i", str(s)]

    # Map: only video+audio from input0 (avoid internal subs default conflicts), then each subtitle input
    cmd += ["-map", "0:v?", "-map", "0:a?"]
    for i in range(1, 1 + len(subs)):
        cmd += ["-map", f"{i}:0"]

    cmd += ["-c", "copy"]

    if len(subs) > 0:
        cmd += ["-disposition:s:0", "default"]
        for j in range(1, len(subs)):
            cmd += [f"-disposition:s:{j}", "0"]

    cmd += [str(dst_mkv)]
    run_subprocess(cmd)

def mux_to_mkv_best(src_video: Path, subs: list[Path], dst_mkv: Path) -> tuple[bool, str]:
    """
    Try mkvmerge first, then ffmpeg.
    Returns (success, tool_used_or_reason).
    """
    try:
        mux_to_mkv_mkvmerge(src_video, subs, dst_mkv)
        return True, "mkvmerge"
    except Exception as e_mkvmerge:
        try:
            mux_to_mkv_ffmpeg(src_video, subs, dst_mkv)
            return True, "ffmpeg"
        except Exception as e_ffmpeg:
            return False, f"mkvmerge error: {e_mkvmerge} | ffmpeg error: {e_ffmpeg}"

def scan_for_any_subtitles(source_root: Path, is_big_course: bool) -> tuple[bool, int, int]:
    """
    Scans course structure to see whether any external subtitles exist at all.
    Returns: (found_any, videos_count, videos_with_subs_count)
    """
    if is_big_course:
        season_folders = [x for x in source_root.iterdir() if x.is_dir() and x.name not in IGNORE_FOLDERS]
    else:
        season_folders = [source_root]

    videos_count = 0
    videos_with_subs = 0

    for season_folder in season_folders:
        groups = [x for x in season_folder.iterdir() if x.is_dir() and x.name not in IGNORE_FOLDERS] if is_big_course else [season_folder]
        for group in groups:
            videos = [f for f in group.rglob('*') if f.is_file() and f.suffix.lower() in VIDEO_EXTS]
            for v in videos:
                videos_count += 1
                subs = detect_subtitles_for_video(v)
                if subs:
                    videos_with_subs += 1

    return (videos_with_subs > 0, videos_count, videos_with_subs)

def process_course(source_root, apply_changes=False, is_big_course=True, merge_subs_to_mkv=False):
    destination_root = source_root.parent / f"{source_root.name} - Plex"
    print_tree(0, f"📂 {destination_root.name}")

    potential_seasons = sorted(
        [x for x in source_root.iterdir() if x.is_dir() and x.name not in IGNORE_FOLDERS]
    ) if is_big_course else [source_root]

    season_counter = 1

    for s_idx, season_folder in enumerate(potential_seasons):
        season_dest_name = (
            f"Season {season_counter:02d} - {safe_filename(clean_name(season_folder.name))}"
            if is_big_course else "Season 01"
        )
        target_season_path = destination_root / season_dest_name
        print_tree(1, f"📂 {season_dest_name}", is_last=(s_idx == len(potential_seasons) - 1))

        groups = sorted([x for x in season_folder.iterdir() if x.is_dir() and x.name not in IGNORE_FOLDERS]) if is_big_course else [season_folder]
        current_episode_start = 1

        for g_idx, group in enumerate(groups):
            videos = sorted([f for f in group.rglob('*') if f.is_file() and f.suffix.lower() in VIDEO_EXTS])
            if not videos:
                continue

            start_ep, end_ep = current_episode_start, current_episode_start + len(videos) - 1
            group_folder_name = f"EP{start_ep:03d}-{end_ep:03d} - {safe_filename(clean_name(group.name))}"
            target_group_path = target_season_path / group_folder_name
            target_assets_path = target_group_path / "Assets"
            print_tree(2, f"📦 {group_folder_name}", is_last=(g_idx == len(groups) - 1))

            ep_num, folder_ep_map = start_ep, {}

            for video in videos:
                safe_title = safe_filename(clean_name(video.parent.name))
                subs = detect_subtitles_for_video(video)

                out_ext = ".mkv" if (merge_subs_to_mkv and len(subs) > 0) else video.suffix.lower()
                new_vid_name = truncate_middle(f"S{season_counter:02d}E{ep_num:03d} - {safe_title}{out_ext}")
                target_video = target_group_path / new_vid_name
                folder_ep_map[video.parent] = ep_num

                if apply_changes:
                    target_group_path.mkdir(parents=True, exist_ok=True)

                    if merge_subs_to_mkv and len(subs) > 0:
                        ok, tool_or_err = mux_to_mkv_best(video, subs, target_video)
                        if ok:
                            print_tree(3, f"🎬 {new_vid_name}  (muxed via {tool_or_err}, default sub = {subs[0].name})")
                        else:
                            # Fallback: copy separately
                            fallback_vid_name = truncate_middle(
                                f"S{season_counter:02d}E{ep_num:03d} - {safe_title}{video.suffix.lower()}"
                            )
                            fallback_target_video = target_group_path / fallback_vid_name
                            shutil.copy2(prepare_windows_path(video), prepare_windows_path(fallback_target_video))
                            print_tree(3, f"🎬 {fallback_vid_name}")

                            for sub_file in subs:
                                new_sub_name = truncate_middle(
                                    f"S{season_counter:02d}E{ep_num:03d} - {safe_title}{sub_file.suffix.lower()}"
                                )
                                shutil.copy2(prepare_windows_path(sub_file), prepare_windows_path(target_group_path / new_sub_name))
                                print_tree(3, f"└── 📄 {new_sub_name}")

                            print_tree(3, f"⚠️  MKV mux failed, copied separately ({tool_or_err})")
                    else:
                        # Normal copy
                        shutil.copy2(prepare_windows_path(video), prepare_windows_path(target_video))
                        print_tree(3, f"🎬 {new_vid_name}")

                        for sub_file in subs:
                            new_sub_name = truncate_middle(
                                f"S{season_counter:02d}E{ep_num:03d} - {safe_title}{sub_file.suffix.lower()}"
                            )
                            shutil.copy2(prepare_windows_path(sub_file), prepare_windows_path(target_group_path / new_sub_name))
                            print_tree(3, f"└── 📄 {new_sub_name}")
                else:
                    # Preview
                    if merge_subs_to_mkv and len(subs) > 0:
                        print_tree(3, f"🎬 {new_vid_name}  (will mux {len(subs)} sub(s) into MKV; default = first found)")
                        print_tree(3, f"└── 📄 default subtitle: {subs[0].name}")
                        for sub_file in subs[1:]:
                            print_tree(3, f"└── 📄 subtitle: {sub_file.name}")
                    else:
                        print_tree(3, f"🎬 {new_vid_name}")
                        for sub_file in subs:
                            new_sub_name = truncate_middle(
                                f"S{season_counter:02d}E{ep_num:03d} - {safe_title}{sub_file.suffix.lower()}"
                            )
                            print_tree(3, f"└── 📄 {new_sub_name}")

                ep_num += 1

            assets = [f for f in group.rglob('*') if f.is_file() and is_asset(f)]
            if assets:
                print_tree(3, f"📂 Assets")
                if apply_changes:
                    target_assets_path.mkdir(parents=True, exist_ok=True)

                for a_idx, file in enumerate(assets):
                    prefix = f"S{season_counter:02d}E{folder_ep_map[file.parent]:03d} - " if file.parent in folder_ep_map else ""
                    final_asset_name = truncate_middle(
                        safe_filename(f"{prefix}{file.stem} - {clean_name(file.parent.name)}{file.suffix.lower()}")
                    )
                    if apply_changes:
                        shutil.copy2(prepare_windows_path(file), prepare_windows_path(target_assets_path / final_asset_name))
                    print_tree(4, f"🖼️  {final_asset_name}", is_last=(a_idx == len(assets) - 1))

            current_episode_start = get_next_start_index(end_ep)

        season_counter += 1

if __name__ == "__main__":
    path_input = input("Enter course path: ").strip().strip('"')
    source_path = Path(path_input)
    if not source_path.exists():
        exit("Path not found.")

    is_big = input("Big Course with Seasons? [y/n]: ").lower().startswith('y')

    # Scan first, THEN ask about merging if subtitles are found
    found_any_subs, total_videos, videos_with_subs = scan_for_any_subtitles(source_path, is_big)
    merge = False
    if found_any_subs:
        print(f"\nDetected external subtitles for {videos_with_subs}/{total_videos} video(s).")
        merge = input("Merge those videos into MKV with embedded subtitles? [y/n]: ").lower().startswith('y')
    else:
        print("\nNo external subtitles detected in the source course. MKV merging will be skipped.")

    print("\n--- TREE PREVIEW ---")
    process_course(source_path, apply_changes=False, is_big_course=is_big, merge_subs_to_mkv=merge)

    if input("\nType 'yes' to start copying: ").lower() == "yes":
        process_course(source_path, apply_changes=True, is_big_course=is_big, merge_subs_to_mkv=merge)
        print("\nDone!")
