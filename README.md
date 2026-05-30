# photo-export-date-fixer

Two small, **single-file, zero-dependency Python** scripts that repair the *capture dates* of photos you exported from **iCloud (Apple Privacy Export)** and **Google Photos (Takeout)** — directly on your local files, with **no Mac, no Photos library, no Immich server, and no exiftool required**.

> **Honest scope first:** these are lightweight personal scripts, not a replacement for the big mature tools. If you run an Immich server or still have your Mac Photos library, the tools listed below are more capable. These scripts shine when you *just have a pile of export files on a Windows/Linux disk* and want the timeline fixed in place. Each was tested on a real export (Google: ~11.8k files; iCloud: ~18.5k files).

---

## 📦 Download & run — no Python needed (Windows)

Not a programmer? Grab the prebuilt Windows app from the [**Releases**](../../releases) page — **no Python, nothing to install:**

1. Open [**Releases**](../../releases) and download **`PhotoDateFixer-windows-x64.zip`**.
2. Unzip it, open the folder, double-click **`PhotoDateFixer.exe`**.
3. Follow the menu: pick Google / iCloud → drag your photo folder into the window → choose options → it **previews first and asks before changing anything**.

> Windows only. Antivirus sometimes flags PyInstaller-built EXEs as "unknown" — that's a common false positive, not malware; choose *Run anyway*. Type / paste / drag the folder path (Chinese paths work fine).

---

## `icloud_fix.py` — Apple / iCloud Privacy Export date fixer ⭐ (the one that fills a real gap)

When you request your data from **privacy.apple.com** ("iCloud Photos, parts 1..N"), the real capture time is **not in the files** — it lives in the `Photo Details*.csv` sidecar tables (`imgName, originalCreationDate, ...`, time as GMT text like `Sunday August 13,2023 4:01 PM GMT`). After unzipping, every file's modified-date becomes the *export day*, so the timeline is scrambled, and many JPEGs have no EXIF at all.

There is **no popular, focused tool that fixes this in place.** `immich-go` parses the same CSV but is an *uploader* (needs a running Immich server, writes to its DB, not your files). `osxphotos` reads a *live* macOS Photos library, not the export zip. Everything else is 1–7★ scripts or hand-rolled `exiftool -csv=` commands that ignore timezones and filename mismatches.

**What this script does:**
- Parses **all** `Photo Details*.csv`, builds `imgName → originalCreationDate`
- Matches every media file, with fallbacks for `_Original` / `-N` filename variants
- Converts **GMT → your local timezone**
- Writes the date **in place**: file modified-time (mtime) for every type, plus **EXIF `DateTimeOriginal` for JPEGs that lack it**
- Handles HEIC / MOV / PNG / JPEG (non-JPEG get mtime only)

```bash
pip install piexif                       # optional, only needed for --exif (JPEG EXIF)
python icloud_fix.py "D:\iCloud相册" --exif --dry-run   # preview, touches nothing
python icloud_fix.py "D:\iCloud相册" --exif             # apply in place
#   --utc   keep raw GMT instead of converting to local time
```

---

## `gpth_lite.py` — Google Photos Takeout organizer

Google Takeout scatters photos across year/album folders, strips EXIF dates, and stores the real time in per-photo `.json` sidecars (modern exports use truncated `*.supplemental-metadata.json` names). This script matches each photo to its JSON and rebuilds a clean, deduplicated, date-correct library — or fixes dates in place.

**Be honest about where this sits:** the Google-Takeout space is crowded and the leaders are stronger than a single script. Use them if they fit:

| Tool | Lang | Why you might prefer it |
|---|---|---|
| [immich-go](https://github.com/simulot/immich-go) | Go | 6.2k★, single binary, robust matching, if you're uploading to **Immich** |
| [GooglePhotosTakeoutHelper](https://github.com/TheLastGimbus/GooglePhotosTakeoutHelper) | Dart | 5.7k★, the classic "organize into a timeline folder" tool |
| [Xentraxx/...Neo](https://github.com/Xentraxx/GooglePhotosTakeoutHelper) | Dart | most complete single tool (11-stage matching, motion photos, NFC) |

**Where `gpth_lite.py` is still useful:** it's a **single readable file, pure standard library**, no exiftool / Node / binary download — easy to audit and tweak. It also explicitly handles the Chinese edited suffix **`-已编辑`** (the Neo localization table lists `-编辑`, which can miss real Chinese exports), the brutal 46-char truncation (bidirectional / longest-common-prefix matching), `(n)` treated both as a literal name part *and* a duplicate index, and `IMG_xxxx.MP4 → IMG_xxxx.HEIC` motion-photo date borrowing. On a real ~11.8k-file Chinese export it matched **98%** of files to JSON (the rest fall back to filename/folder year, 0 left dateless).

```bash
pip install piexif                                   # optional, for --exif (JPEG)
python gpth_lite.py "D:\Takeout\Google 相册"          # copy → year folders, dedup, fix dates
python gpth_lite.py "D:\Takeout\Google 相册" --in-place --exif   # just fix dates in place
#   --by year|month|flat   --move   --albums csv|copy|skip   --dry-run   --delete-json
```

---

## Requirements

- **Python 3.8+** (tested on 3.14). No third-party packages required for the core (mtime) behavior.
- **Optional:** `pip install piexif` to enable writing EXIF `DateTimeOriginal`/GPS into JPEGs.

## Limitations (read these)

- EXIF writing is JPEG-only (via `piexif`). **HEIC / MOV / MP4 / PNG get the corrected modified-time (mtime) only** — Windows Explorer and most importers sort correctly by it, but some apps read "date taken" from HEIC EXIF, which these scripts don't write. For full HEIC/video EXIF you'd still need `exiftool`.
- These edit your files (EXIF write rewrites JPEGs; mtime changes timestamps). Always run `--dry-run` first, and keep a backup of irreplaceable photos.

---

## 中文说明

两个**单文件、零依赖**的 Python 脚本，用来修复从 **iCloud（苹果隐私数据导出）** 和 **Google 相册（Takeout）** 导出的照片的**拍摄日期**，直接改本地文件，**不需要 Mac、不需要 Photos 库、不需要 Immich 服务器、不需要 exiftool**。

- **`icloud_fix.py`（主打，填空白）**：苹果隐私导出的拍摄时间藏在 `Photo Details*.csv` 的 `originalCreationDate`（GMT 文本）里，导出后文件时间全变成导出当天。本脚本解析 CSV、按文件名匹配（含 `_Original`/`-N` 兜底）、**GMT 转本地时区**、**原地**写回修改时间 + 给缺 EXIF 的 jpg 补拍摄日期。GitHub 上没有专做这件事的成熟工具——`immich-go` 要跑 Immich 服务器，`osxphotos` 读的是活的 Mac 相册库。真实 1.85 万文件实测 100% 匹配。
- **`gpth_lite.py`（Google Takeout）**：这块工具已经很多且更强（immich-go / TheLastGimbus / Neo），本脚本优势只是**单文件、纯标准库、可读可改**，并明确处理中文 **`-已编辑`** 后缀（Neo 的表里是 `-编辑`，可能漏匹配）。真实 1.18 万中文文件实测 98% 命中 JSON。

⚠ EXIF 写入仅支持 jpg；HEIC/视频只改修改时间。动手前先 `--dry-run`，重要照片请先备份。

### 📦 不会 Python？下载即用（Windows）

到 **[Releases](../../releases)** 页下载 **`PhotoDateFixer-windows-x64.zip`** → 解压 → 双击里面的 **`PhotoDateFixer.exe`**，跟着菜单走（选 Google/iCloud → 把照片文件夹拖进窗口 → 选项 → 先预览、确认后才改）。仅限 Windows；杀软可能误报（PyInstaller 通病，非病毒），点"仍要运行"即可。

## License

MIT — see [LICENSE](LICENSE).
