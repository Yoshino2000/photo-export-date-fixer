# -*- coding: utf-8 -*-
"""
icloud_fix —— 修正 iCloud 官方导出照片的日期
============================================
iCloud 导出（隐私数据导出）的元数据放在一堆 `Photo Details*.csv` 里，
字段 originalCreationDate 是真实拍摄时间（GMT/UTC，如 "Sunday August 13,2023 4:01 PM GMT"）。
导出后所有文件的「修改日期」都变成了导出当天，时间线全乱；很多 jpg 还没有 EXIF。

本脚本（原地、不移动文件）：
  1. 读所有 Photo Details*.csv，建 文件名 -> 拍摄时间 映射
  2. 遍历所有媒体文件，按文件名匹配（含 _Original / -N 兜底）
  3. 把 GMT 时间转成本地时区(北京 +8)，写回：
        - 文件修改时间 mtime（所有类型）
        - EXIF 拍摄日期（仅 jpg，--exif，给原本没有的补上）

用法：
    python icloud_fix.py "D:\\iCloud相册" --exif --dry-run   # 先预览
    python icloud_fix.py "D:\\iCloud相册" --exif             # 正式原地修
    加 --utc 可保留 GMT 原值不转北京时间
"""
import os, sys, glob, csv, re, argparse
from datetime import datetime, timezone

try:
    import piexif
    HAS_PIEXIF = True
except Exception:
    HAS_PIEXIF = False

DATE_FMTS = (
    "%A %B %d,%Y %I:%M %p GMT",
    "%A %B %d,%Y %I:%M:%S %p GMT",
    "%A, %B %d, %Y %I:%M %p GMT",
)
MEDIA_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".mov", ".mp4",
              ".m4v", ".gif", ".bmp", ".tiff", ".tif", ".dng", ".webp"}


def parse_dt(s):
    s = s.strip().strip('"')
    for fmt in DATE_FMTS:
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None


def load_meta(root):
    meta = {}
    for c in glob.glob(os.path.join(root, "**", "Photo Details*.csv"), recursive=True):
        try:
            with open(c, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    n = (row.get("imgName") or "").strip()
                    d = (row.get("originalCreationDate") or "").strip()
                    if n and d:
                        meta.setdefault(n, d)
        except Exception as e:
            print("  CSV 读取失败:", c, e)
    return meta


def lookup(name, meta):
    """文件名 -> 拍摄时间字符串。带 _OriginalN / -N 兜底。"""
    if name in meta:
        return meta[name]
    stem, ext = os.path.splitext(name)
    for cand in (re.sub(r"_Original\d*$", "", stem) + ext,
                 re.sub(r"-\d+$", "", stem) + ext):
        if cand != name and cand in meta:
            return meta[cand]
    return None


def apply_exif(path, dt_local):
    """仅 jpg：写 EXIF 拍摄日期。返回是否写了。"""
    if not HAS_PIEXIF or os.path.splitext(path)[1].lower() not in (".jpg", ".jpeg"):
        return False
    try:
        try:
            ex = piexif.load(path)
        except Exception:
            ex = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
        s = dt_local.strftime("%Y:%m:%d %H:%M:%S").encode("ascii")
        ex.setdefault("Exif", {})
        ex.setdefault("0th", {})
        ex["Exif"][piexif.ExifIFD.DateTimeOriginal] = s
        ex["Exif"][piexif.ExifIFD.DateTimeDigitized] = s
        ex["0th"][piexif.ImageIFD.DateTime] = s
        piexif.insert(piexif.dump(ex), path)
        return True
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description="原地修正 iCloud 导出照片的拍摄日期")
    ap.add_argument("root", help="iCloud相册 目录")
    ap.add_argument("--exif", action="store_true", help="给 jpg 补写 EXIF 拍摄日期")
    ap.add_argument("--utc", action="store_true", help="保留 GMT 原值，不转本地时区")
    ap.add_argument("--dry-run", action="store_true", help="只预览不动手")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        sys.exit("找不到目录: " + root)
    if args.exif and not HAS_PIEXIF:
        print("⚠ 未装 piexif，EXIF 跳过、只改 mtime。 pip install piexif\n")

    print(f"扫描 CSV: {root}")
    meta = load_meta(root)
    print(f"CSV 记录数: {len(meta)}")
    tzmode = "保留GMT" if args.utc else "转本地时区(+8)"
    print(f"时区: {tzmode}   EXIF: {'on' if (args.exif and HAS_PIEXIF) else 'off'}"
          f"   模式: {'预览' if args.dry_run else '原地修改'}\n")

    files = [p for p in glob.glob(os.path.join(root, "**", "*"), recursive=True)
             if os.path.isfile(p) and os.path.splitext(p)[1].lower() in MEDIA_EXTS]
    total = len(files)
    print(f"媒体文件数: {total}\n")

    ok = exif_n = miss = 0
    miss_list = []
    for i, p in enumerate(files, 1):
        if i % 2000 == 0 or i == total:
            print(f"  进度 {i}/{total}")
        d = lookup(os.path.basename(p), meta)
        dt = parse_dt(d) if d else None
        if not dt:
            miss += 1
            if len(miss_list) < 20:
                miss_list.append(os.path.basename(p))
            continue
        dt_local = dt if args.utc else dt.astimezone()
        if args.dry_run:
            ok += 1
            continue
        # 先写 EXIF（会重写文件），再设 mtime，避免 mtime 被重置
        if args.exif and HAS_PIEXIF and apply_exif(p, dt_local):
            exif_n += 1
        ts = dt.timestamp()        # 绝对 Unix 时间；系统按本地时区显示即北京时间
        try:
            os.utime(p, (ts, ts))
            ok += 1
        except Exception:
            miss += 1

    print("\n================ 完成 ================")
    print(f"媒体文件总数      : {total}")
    print(f"修正日期成功      : {ok}")
    if args.exif and HAS_PIEXIF:
        print(f"写入 EXIF 张数    : {exif_n}")
    print(f"未匹配跳过        : {miss}")
    if miss_list:
        print(f"  未匹配样本: {miss_list[:10]}")
    if args.dry_run:
        print("（--dry-run 预览，未改动任何文件）")
    print("=====================================")


if __name__ == "__main__":
    main()
