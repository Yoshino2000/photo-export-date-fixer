# -*- coding: utf-8 -*-
"""
icloud_fix —— 修正 iCloud 官方导出照片的日期
============================================
iCloud 导出（隐私数据导出）的元数据放在一堆 `Photo Details*.csv` 里，
字段 originalCreationDate 是真实拍摄时间（GMT/UTC，如 "Sunday August 13,2023 4:01 PM GMT"）。
导出后所有文件的「修改日期」都变成了导出当天，时间线全乱；很多 jpg 还没有 EXIF。

本脚本（原地、不移动文件）：
  1. 读所有 Photo Details*.csv，建 文件名 -> 拍摄时间 映射（同名多日期会告警跳过，避免写错）
  2. 用 os.walk 遍历媒体文件，按文件名匹配（含 _Original / -N 兜底）
  3. 把 GMT 时间转成本机本地时区（可用 --tz 指定固定偏移、--utc 保留 GMT），写回：
        - 文件修改时间 mtime（所有类型）
        - EXIF 拍摄日期（仅 jpg，--exif；默认只给“没有拍摄日期”的补，不覆盖相机原值）
  4. EXIF 采用“临时文件 + 原子替换”写入，中途中断也不会损坏原图
  5. 没匹配上/写失败的文件会导出一份「未处理清单.csv」供排查

用法：
    python icloud_fix.py "D:\\iCloud相册" --exif --dry-run   # 先预览
    python icloud_fix.py "D:\\iCloud相册" --exif             # 正式原地修
常用可选项：
    --overwrite-exif  连已有拍摄日期的 jpg 也覆盖（默认只补缺失的）
    --tz 8            指定写入用的时区偏移（小时）；不传=本机时区；--utc=保留 GMT 原值
    --backup          写 EXIF 前给 jpg 存一份 .bak

注意：不要在 OneDrive / iCloud 同步目录里直接原地跑（可能被云端回滚）；先暂停同步或复制到本地盘。
"""
import os, sys, csv, re, argparse, shutil, tempfile
from datetime import datetime, timezone, timedelta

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
CSV_ENCODINGS = ("utf-8-sig", "gbk", "utf-16")


def parse_dt(s):
    s = s.strip().strip('"')
    for fmt in DATE_FMTS:
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except Exception:
            pass
    return None


def _read_csv_rows(path):
    """按多种编码尝试读 CSV，避免被 Excel 另存成 GBK/UTF-16 时整批读失败。"""
    for enc in CSV_ENCODINGS:
        try:
            with open(path, encoding=enc, newline="") as f:
                return list(csv.DictReader(f))
        except UnicodeError:
            continue
    with open(path, encoding="utf-8", errors="ignore", newline="") as f:
        return list(csv.DictReader(f))


def load_meta(root):
    """返回 (meta: 文件名->拍摄时间, conflicts: 同名但日期不一致的文件名集合)。"""
    meta, conflicts = {}, set()
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            if fn.startswith("Photo Details") and fn.lower().endswith(".csv"):
                try:
                    rows = _read_csv_rows(os.path.join(dirpath, fn))
                except Exception as e:
                    print("  CSV 读取失败:", fn, e)
                    continue
                for row in rows:
                    n = (row.get("imgName") or "").strip()
                    d = (row.get("originalCreationDate") or "").strip()
                    if not (n and d):
                        continue
                    if n in meta:
                        if meta[n] != d:
                            conflicts.add(n)      # 同名不同日期：不可靠，后面跳过
                    else:
                        meta[n] = d
    return meta, conflicts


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


def apply_exif(path, dt_local, overwrite=False):
    """仅 jpg：写 EXIF 拍摄日期。原子写（临时文件 + os.replace），中断不损坏原图。
       默认只在“没有 DateTimeOriginal”时写，不覆盖相机原始拍摄时间。返回是否写了。"""
    if not HAS_PIEXIF or os.path.splitext(path)[1].lower() not in (".jpg", ".jpeg"):
        return False
    try:
        try:
            ex = piexif.load(path)
        except Exception:
            ex = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
        if not overwrite and ex.get("Exif", {}).get(piexif.ExifIFD.DateTimeOriginal):
            return False    # 已有拍摄日期，默认不动
        s = dt_local.strftime("%Y:%m:%d %H:%M:%S").encode("ascii")
        ex.setdefault("Exif", {})
        ex.setdefault("0th", {})
        ex["Exif"][piexif.ExifIFD.DateTimeOriginal] = s
        ex["Exif"][piexif.ExifIFD.DateTimeDigitized] = s
        ex["0th"][piexif.ImageIFD.DateTime] = s
        data = piexif.dump(ex)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path) or ".", suffix=".tmp")
        os.close(fd)
        try:
            piexif.insert(data, path, new_file=tmp)   # 读原图、写到临时文件
            os.replace(tmp, path)                      # 原子替换
        except Exception:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        return True
    except Exception:
        return False


def main():
    ap = argparse.ArgumentParser(description="原地修正 iCloud 导出照片的拍摄日期")
    ap.add_argument("root", help="iCloud相册 目录")
    ap.add_argument("--exif", action="store_true", help="给 jpg 补写 EXIF 拍摄日期")
    ap.add_argument("--overwrite-exif", action="store_true",
                    help="连已有拍摄日期的 jpg 也覆盖（默认只补缺失的）")
    ap.add_argument("--tz", type=float, default=None,
                    help="写入用的时区偏移(小时)，如 8；不传=本机时区")
    ap.add_argument("--utc", action="store_true", help="保留 GMT 原值，不转时区")
    ap.add_argument("--backup", action="store_true", help="写 EXIF 前给 jpg 存一份 .bak")
    ap.add_argument("--dry-run", action="store_true", help="只预览不动手")
    args = ap.parse_args()

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        sys.exit("找不到目录: " + root)
    if args.exif and not HAS_PIEXIF:
        print("⚠ 未装 piexif，EXIF 跳过、只改 mtime。 pip install piexif\n")

    tzinfo = None if args.tz is None else timezone(timedelta(hours=args.tz))
    if args.utc:
        tzmode = "保留GMT原值"
    elif args.tz is not None:
        tzmode = f"固定 UTC{args.tz:+g}"
    else:
        tzmode = "本机本地时区"

    print(f"扫描 CSV: {root}")
    meta, conflicts = load_meta(root)
    print(f"CSV 记录数: {len(meta)}   同名多日期(将跳过): {len(conflicts)}")
    print(f"时区: {tzmode}   EXIF: {'on' if (args.exif and HAS_PIEXIF) else 'off'}"
          f"{'(覆盖)' if args.overwrite_exif else '(仅补缺失)'}"
          f"   模式: {'预览' if args.dry_run else '原地修改'}\n")

    files = []
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            if os.path.splitext(fn)[1].lower() in MEDIA_EXTS:
                files.append(os.path.join(dirpath, fn))
    total = len(files)
    print(f"媒体文件数: {total}\n")

    ok = exif_n = 0
    reasons = {"同名多日期跳过": 0, "CSV无记录": 0, "日期无法解析": 0, "修改时间写入失败": 0}
    unmatched = []   # (路径, 原因)
    for i, p in enumerate(files, 1):
        if i % 2000 == 0 or i == total:
            print(f"  进度 {i}/{total}")
        name = os.path.basename(p)
        if name in conflicts:
            reasons["同名多日期跳过"] += 1
            unmatched.append((p, "同名多日期跳过"))
            continue
        d = lookup(name, meta)
        if not d:
            reasons["CSV无记录"] += 1
            unmatched.append((p, "CSV无记录"))
            continue
        dt = parse_dt(d)
        if not dt:
            reasons["日期无法解析"] += 1
            unmatched.append((p, "日期无法解析: " + d))
            continue
        dt_local = dt if args.utc else dt.astimezone(tzinfo)
        if args.dry_run:
            ok += 1
            continue
        if args.backup and args.exif and HAS_PIEXIF \
                and os.path.splitext(p)[1].lower() in (".jpg", ".jpeg"):
            try:
                if not os.path.exists(p + ".bak"):
                    shutil.copy2(p, p + ".bak")
            except Exception:
                pass
        if args.exif and HAS_PIEXIF and apply_exif(p, dt_local, args.overwrite_exif):
            exif_n += 1
        # mtime 与 EXIF 显示同一墙钟：把目标墙钟当本地时间取绝对时间戳
        ts = dt_local.replace(tzinfo=None).timestamp()
        try:
            os.utime(p, (ts, ts))
            ok += 1
        except Exception:
            reasons["修改时间写入失败"] += 1
            unmatched.append((p, "修改时间写入失败"))

    # 未处理清单
    if unmatched:
        rpt = os.path.join(root, "未处理清单.csv")
        try:
            with open(rpt, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["文件", "原因"])
                w.writerows(unmatched)
            print(f"\n未处理清单已导出: {rpt}")
        except Exception as e:
            print("  (未处理清单导出失败:", e, ")")

    print("\n================ 完成 ================")
    print(f"媒体文件总数      : {total}")
    print(f"修正日期成功      : {ok}")
    if args.exif and HAS_PIEXIF:
        print(f"写入 EXIF 张数    : {exif_n}")
    miss = sum(reasons.values())
    print(f"未处理            : {miss}")
    for k, v in reasons.items():
        if v:
            print(f"    {k:<12}: {v}")
    if args.dry_run:
        print("（--dry-run 预览，未改动任何照片）")
    print("=====================================")


if __name__ == "__main__":
    main()
