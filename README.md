Here is a comprehensive GitHub repository structure, including the **README.md** (Description) and **Wiki** content, tailored specifically for the Python script provided.

---

### Repository Name Suggestion

**`coursera-plex-organizer`** or **`coursera-dl-postprocessor`**

### Short Description

A Python tool to reorganize, rename, and process `coursera-dl` downloads into a clean, Plex/Jellyfin-compatible folder structure with optional subtitle embedding (MKV/FFmpeg).

---

# 📄 README.md

## Coursera to Plex Renamer & Organizer

**Turn messy Coursera downloads into a clean, binge-worthy library.**

This script processes course materials downloaded via `coursera-dl`. It restructures the complex folder hierarchy into a standard TV Show format (`S01E01`) compatible with Plex, Jellyfin, and Emby. It also features intelligent subtitle embedding (Muxing) to keep your library clean.

### ✨ Key Features

* **Plex Standard Naming:** Automatically renames files to `SxxExx - Title` format so metadata agents can scrape them correctly.
* **Smart Muxing:** Detects external subtitle files (`.srt`, `.vtt`) and embeds them directly into the video container (`.mkv`) as soft subtitles.
* *Prioritizes `MKVToolNix` (mkvmerge), falls back to `FFmpeg` automatically.*


* **Asset Management:** Moves non-video files (PDFs, ZIPs, source code) into a dedicated `Assets/` subfolder per episode group, keeping your library view clean.
* **Windows Friendly:** Automatically truncates filenames that exceed the Windows 260-character limit while preserving the file extension.
* **Tree Preview:** Shows a visual "Dry Run" of the file structure before any changes are made.

### 🚀 Prerequisites

1. **Python 3.6+**
2. **(Optional) MKVToolNix:** For the best subtitle merging experience.
3. **(Optional) FFmpeg:** As a fallback if MKVToolNix is missing.

### 📥 Installation

1. Clone this repository or download the script.
2. Install dependencies (Standard library only, no `pip install` required).
3. **Configuration (Optional):** Open the script and edit the `MANUAL TOOL PATHS` section if `ffmpeg` or `mkvmerge` are not in your system PATH.

```python
# Inside the script:
MKVMERGE_PATH = r"C:\Program Files\MKVToolNix\mkvmerge.exe"
FFMPEG_PATH = r"C:\ffmpeg\bin\ffmpeg.exe"

```

### 💻 Usage

Run the script via terminal/command prompt:

```bash
python coursera-dl-plex-renamer_v3.py

```

1. **Paste the path** to your downloaded course folder.
2. **Select Course Structure:**
* `y` for **Big Course**: Treat top-level folders as "Seasons" (e.g., Week 1, Week 2).
* `n` for **Small Course**: Treat the folder as a single season.


3. **Subtitle Merging:** If external subtitles are detected, the script will ask if you want to merge them into MKV files.
4. **Review:** Check the generated Tree structure.
5. **Execute:** Type `yes` to begin the copy/mux process.

> **Note:** The script **Copies** files to a new folder ending in ` - Plex`. It does not delete your original files.

---

# 📖 Wiki Documentation

## Home

Welcome to the `coursera-plex-organizer` Wiki. This tool is designed for digital hoarders and learners who want to archive their Coursera content in a local media server without the headache of manual renaming.

## How it Works

The script performs a non-destructive copy. It creates a new folder adjacent to your source folder named `[Course Name] - Plex`.

### Folder Mapping Logic

| Source (coursera-dl) | Target (Plex) |
| --- | --- |
| **Course Root** | **Show Name** |
| `01_week-1` (Folder) | `Season 01 - Week 1` |
| `02_week-2` (Folder) | `Season 02 - Week 2` |
| `01_lecture-name.mp4` | `S01E01 - Lecture Name.mp4` |
| `01_lecture-name.srt` | *(Embedded into MKV or copied alongside)* |
| `slides.pdf` | `.../Assets/S01E01 - slides - Lecture Name.pdf` |

### Episode Numbering

The script handles gaps between modules intelligently.

* **Week 1** might contain episodes 1-10.
* **Week 2** will automatically start at episode 11 (or the next rounded decimal, e.g., 20) to ensure Plex plays them in continuous order.

## Subtitle Processing

The script's standout feature is handling the mess of subtitle files often included with downloads.

### The Logic

1. **Detection:** The script scans for `.srt`, `.vtt`, or `.ass` files that share the same filename stem as a video.
2. **Muxing (Optional):**
* If you choose to merge, the script creates a new `.mkv` container.
* It copies the video/audio streams (no re-encoding, preserving quality).
* It embeds all found subtitles.
* **Default Flag:** The *first* detected subtitle file is flagged as the "Default" track so players load it automatically.


3. **Fallback:** If you choose not to merge (or if tools fail), it simply renames the subtitle file to match the video (e.g., `S01E01.en.srt`) so Plex can still read it externally.

## Troubleshooting

### "Tool not found"

If you see warnings about `mkvmerge` or `ffmpeg` not being found:

1. Ensure you have installed MKVToolNix or FFmpeg.
2. Add them to your System Environment Variables (PATH).
3. **OR:** Edit lines 18-23 of the script to point directly to the `.exe` files.

### "Path not found"

Ensure you are pasting the full absolute path. On Windows, you can Shift+Right Click a folder and select "Copy as path". Remove surrounding quotes if pasting manually, though the script attempts to strip them.

### Filename too long?

Windows has a 260-character path limit. The script uses a helper function `truncate_middle` to shorten filenames like:
`S01E05 - Very Long Title That Goes On...End of Title.mp4`.
It also uses the `\\?\` prefix for Windows paths to attempt to bypass this limit during file operations.
