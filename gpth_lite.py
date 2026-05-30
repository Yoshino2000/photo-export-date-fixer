#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gpth_lite —— 一个更简单好用的 Google 相册 Takeout 整理工具
========================================================

它做 GooglePhotosTakeoutHelper 做的核心事，但是是一份你能看懂、能改的单文件 Python 脚本：

  1. 扫描整个 Takeout 文件夹（按年份/相册分散的那一堆子目录）
  2. 把每个照片/视频和它的 .json 元数据配对（处理超长截断名、(1)(2) 重复、-已编辑、[Thumb] 等所有坑）
  3. 从 json 里读出正确的“拍摄时间”和 GPS，写回文件：
        - 修改时间 mtime（零依赖，所有文件类型都生效）
        - EXIF 拍摄日期 + GPS（jpg，需 `pip install piexif`；原子写，中断不损坏原图）
  4. 全局按内容去重（同一张照片在“年份文件夹”和“相册文件夹”里只保留一份）
  5. 整理成干净的输出目录（默认按年份，可按年月），相册归属记录到 CSV，信息不丢
  6. 没有 json 的孤儿文件，用 文件名内嵌日期 / 已有EXIF / 文件夹年份 兜底
  7. 没修上日期/复制失败的，导出一份「待核对清单.csv」供排查

最简单的用法（什么参数都不用记）：
    python gpth_lite.py "D:\\Takeout\\Google 相册"

常用参数：
    --out  <目录>      输出目录（默认在 Takeout 同级新建 “Takeout_整理结果”）
    --by   year|month|flat   输出怎么分文件夹（默认 year）
    --move             移动而不是复制（省空间，但会改动原始 Takeout）
    --in-place         不整理、不复制，只就地修正所有文件的日期/EXIF（最快，但会改原文件）
    --exif             写入 EXIF 拍摄日期+GPS（需要 piexif）
    --tz 8             EXIF 写入用的时区偏移(小时)，如 8；不传=本机时区
    --backup           --in-place 写 EXIF 前给 jpg 存一份 .bak
    --albums copy      额外把相册重建成文件夹（复制一份）；默认只写 CSV 记录
    --dry-run          只预览不动手
    --delete-json      整理完后删除原始 .json（仅 --in-place / --move 时建议；不可逆）

只想“原地把日期修对、别动我文件结构”：
    python gpth_lite.py "D:\\Takeout\\Google 相册" --in-place --exif

注意：EXIF 拍摄时间按本机/--tz 指定的时区写；mtime 是绝对时刻。重要照片请先备份，并先用 --dry-run 预览。
"""

import os
import sys
import re
import csv
import json
import shutil
import argparse
import hashlib
import tempfile
from datetime import datetime, timezone, timedelta

# ----- 可选依赖：piexif（写 jpg 的 EXIF 拍摄日期/GPS） -----
try:
    import piexif
    HAS_PIEXIF = True
except Exception:
    HAS_PIEXIF = False

# 写 EXIF/日期用的时区：None=本机本地时区；--tz 可设为固定偏移
TZINFO = None


# ====================================================================
# 1. 常量 / 规则
# ====================================================================

# 媒体扩展名（除此之外、且不是 .json 的都当“可能的媒体”处理）
MEDIA_EXTS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".tif", ".tiff",
    ".heic", ".heif", ".mp4", ".mov", ".m4v", ".3gp", ".avi", ".wmv",
    ".mkv", ".mts", ".dng", ".raw", ".cr2", ".nef", ".arw",
}

# Google 给“编辑过”的照片加的后缀（多语言）。原图与编辑图共用同一个 json。
# 形如  IMG_0186-已编辑.JPG / IMG_0001-edited.jpg / IMG_0002-bearbeitet.jpg
EDITED_MARKERS = [
    "已编辑", "編集済み", "edited", "edytowane", "bearbeitet", "編集",
    "modifié", "modifie", "ha editado", "editado", "editat", "muokattu",
    "redigeret", "bewerkt", "編輯", "수정됨", "отредактировано",
    # Google 还会拼 “-EFFECTS-已编辑” 这种，下面用正则统一兜
]

# json 实际文件名里那个会被截断的中段（按它的所有前缀来识别）
SUPP_TOKENS = ("supplemental-metadata", "metadata")

# 从文件名里直接抠日期的几种常见格式
FILENAME_DATE_PATTERNS = [
    # IMG_20170729_051001 / VID_20160919_174413 / 20141220195045
    (re.compile(r"(?<!\d)(20\d{2})(\d{2})(\d{2})[_-]?(\d{2})(\d{2})(\d{2})(?!\d)"),
     lambda m: (int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6]))),
    # Screenshot_2019-03-12-23-34-07
    (re.compile(r"(20\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})-(\d{2})"),
     lambda m: (int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), int(m[6]))),
    # 2019-03-12 / 20190312（只到天）
    (re.compile(r"(?<!\d)(20\d{2})-?(\d{2})-?(\d{2})(?!\d)"),
     lambda m: (int(m[1]), int(m[2]), int(m[3]), 12, 0, 0)),
]

# “2020 年的照片” / “2016 年的照片” 这类文件夹名里的年份
FOLDER_YEAR_RE = re.compile(r"(19|20)\d{2}")


# ====================================================================
# 2. JSON <-> 媒体 文件名配对（本工具的核心）
# ====================================================================

def _strip_edited(name):
    """去掉 -已编辑 / -edited / -EFFECTS-已编辑 等后缀，返回原图名。没有就原样返回。"""
    stem, ext = os.path.splitext(name)
    for mk in sorted(EDITED_MARKERS, key=len, reverse=True):
        m = re.search(r"[-_ ]" + re.escape(mk) + r"$", stem, re.IGNORECASE)
        if m:
            return stem[:m.start()] + ext
    return name


def _split_dup_index(name):
    """把 'X(1).jpg' 拆成 ('X.jpg', '1')；没有重复序号返回 (name, None)。"""
    m = re.match(r"^(.*)\((\d+)\)(\.[^.]*)$", name)
    if m:
        return m.group(1) + m.group(3), m.group(2)
    return name, None


def _json_stem(jname):
    """
    把一个 json 文件名规约成 (stem, index)。
    例：
      'A.jpg.supplemental-metadata.json' -> ('A.jpg', None)
      'A.jpg.supplemen.json'             -> ('A.jpg', None)   # 被截断
      'A.jpg.supplemen(1).json'          -> ('A.jpg', '1')    # 重复序号
      'A.jpg.json'                       -> ('A.jpg', None)   # 旧格式
      '[Thumb]...4d.json'                -> ('[Thumb]...4d', None) # 整体被截断到没了 token
    """
    if not jname.lower().endswith(".json"):
        return None, None
    stem = jname[:-5]                       # 去掉 .json
    m = re.match(r"^(.*)\((\d+)\)$", stem)  # 去掉末尾的 (n)
    index = None
    if m:
        stem, index = m.group(1), m.group(2)
    dot = stem.rfind(".")                   # 去掉末尾的 .<supplemental-metadata 的任意前缀>
    if dot != -1:
        tail = stem[dot + 1:].lower()
        if tail and any(tok.startswith(tail) for tok in SUPP_TOKENS):
            stem = stem[:dot]
    return stem, index


def _lcp(a, b):
    """最长公共前缀长度。"""
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def build_json_index(dir_path, listing):
    """为一个目录建 json 索引：
       list  —— [(json路径, stem, index)]，给截断兜底用；
       exact —— {(stem, index): json路径}，给精确匹配 O(1) 查表用。"""
    lst, exact = [], {}
    for fn in listing:
        if fn.lower().endswith(".json"):
            stem, index = _json_stem(fn)
            if stem is not None:
                p = os.path.join(dir_path, fn)
                lst.append((p, stem, index))
                exact[(stem, index)] = p
    return {"list": lst, "exact": exact}


def find_json_for(media_name, jindex):
    """
    给一个媒体文件名，在同目录的 json 索引里找最匹配的 json。
    处理：超长截断（双向前缀）、(1)(2) 重复序号、(10) 本就属于文件名、-已编辑 兜到原图、
          重复份没有专属 json 时借原图 json、IMG_0005.MP4 借同主名 HEIC 的 json（动态照片）。
    返回 json 路径或 None。
    """
    exact, jlist = jindex["exact"], jindex["list"]

    # 生成候选目标（媒体侧）：原名 + 去编辑后缀名
    targets = [media_name]
    de = _strip_edited(media_name)
    if de != media_name:
        targets.append(de)

    # 每个目标生成 (base, index) 候选，(n) 同时按两种含义试：
    #   字面：(n) 是文件名本身的一部分  -> (整名, None)
    #   序号：(n) 是 Google 的重复编号  -> (去掉(n)的名, n)
    cands = []
    for t in targets:
        cands.append((t, None))
        base, midx = _split_dup_index(t)
        if midx is not None:
            cands.append((base, midx))

    # 1) 精确匹配：哈希查表 O(1)（绝大多数文件走这里，避免对整目录线性扫）
    for base, midx in cands:
        hit = exact.get((base, midx))
        if hit:
            return hit

    # 2) 超长截断的前缀兜底：线性扫，取公共前缀最长的
    best, best_score = None, -1
    for base, midx in cands:
        for jpath, jstem, jidx in jlist:
            if (midx or None) != (jidx or None):
                continue
            if jstem == base:
                continue  # 精确已在上一步处理
            if jstem.startswith(base) or base.startswith(jstem):
                lcp = _lcp(base, jstem)
                if lcp < min(len(base), len(jstem)) or lcp < 6:
                    continue
                if 1000 + lcp > best_score:
                    best_score, best = 1000 + lcp, jpath
    if best is not None:
        return best

    # 3) 重复份 (n) 没有专属 json 时，借原图（同 base、无序号）的 json —— 同一张、同一拍摄时间
    for base, midx in cands:
        if midx is not None:
            hit = exact.get((base, None))
            if hit:
                return hit

    # 4) 动态照片/Live：同主名不同扩展名借 json（IMG_0005.MP4 借 IMG_0005.HEIC 的 json）
    stem_noext = os.path.splitext(media_name)[0]
    for jpath, jstem, jidx in jlist:
        if (jidx or None) is None and os.path.splitext(jstem)[0] == stem_noext:
            return jpath
    return None


# ====================================================================
# 3. 日期 / GPS 提取（带兜底链）
# ====================================================================

def _dt_from_unix(ts):
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).astimezone(TZINFO)
    except Exception:
        return None


def date_from_json(json_path):
    """从 json 读 photoTakenTime（优先）/ creationTime。返回 (datetime, (lat,lng)|None)。"""
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return None, None
    dt = None
    for key in ("photoTakenTime", "creationTime"):
        node = data.get(key)
        if isinstance(node, dict) and node.get("timestamp"):
            dt = _dt_from_unix(node["timestamp"])
            if dt:
                break
    gps = None
    geo = data.get("geoData") or data.get("geoDataExif") or {}
    lat, lng = geo.get("latitude", 0.0), geo.get("longitude", 0.0)
    if lat or lng:        # 0,0 视为无效
        gps = (lat, lng, geo.get("altitude", 0.0))
    return dt, gps


def date_from_exif(path):
    """读文件已有的 EXIF 拍摄日期（仅在没 json 时兜底）。"""
    if not HAS_PIEXIF:
        return None
    try:
        ex = piexif.load(path)
        for ifd, tag in (("Exif", piexif.ExifIFD.DateTimeOriginal),
                         ("0th", piexif.ImageIFD.DateTime)):
            v = ex.get(ifd, {}).get(tag)
            if v:
                s = v.decode("ascii", "ignore")
                return datetime.strptime(s, "%Y:%m:%d %H:%M:%S")
    except Exception:
        pass
    return None


def date_from_name(name):
    for pat, conv in FILENAME_DATE_PATTERNS:
        m = pat.search(name)
        if m:
            try:
                y, mo, d, h, mi, s = conv(m)
                if 1 <= mo <= 12 and 1 <= d <= 31 and h < 24 and mi < 60 and s < 60:
                    return datetime(y, mo, d, h, mi, s)
            except Exception:
                continue
    return None


def date_from_folder(path):
    parts = os.path.normpath(path).split(os.sep)
    for seg in reversed(parts):
        m = FOLDER_YEAR_RE.search(seg)
        if m:
            y = int(m.group(0))
            if 1990 <= y <= datetime.now().year:
                return datetime(y, 1, 1, 12, 0, 0)
    return None


def resolve_date(media_path, json_path):
    """完整兜底链，返回 (datetime, source字符串, gps)。"""
    name = os.path.basename(media_path)
    gps = None
    if json_path:
        dt, gps = date_from_json(json_path)
        if dt:
            return dt, "json", gps
    dt = date_from_exif(media_path)
    if dt:
        return dt, "exif", gps
    dt = date_from_name(name)
    if dt:
        return dt, "filename", gps
    dt = date_from_folder(media_path)
    if dt:
        return dt, "folder", gps
    return None, "none", gps


# ====================================================================
# 4. 写日期：mtime（永远）+ EXIF（可选 piexif）
# ====================================================================

def apply_mtime(path, dt):
    ts = dt.timestamp()
    try:
        os.utime(path, (ts, ts))
        return True
    except Exception:
        return False


def _deg_to_dms_rational(value):
    value = abs(value)
    d = int(value)
    m = int((value - d) * 60)
    s = round((value - d - m / 60) * 3600 * 100)
    return ((d, 1), (m, 1), (s, 100))


def apply_exif(path, dt, gps):
    """写入 jpg 的 EXIF 拍摄日期 + GPS。原子写（临时文件 + os.replace），中断不损坏原图。
       返回是否写了。"""
    if not HAS_PIEXIF:
        return False
    if os.path.splitext(path)[1].lower() not in (".jpg", ".jpeg"):
        return False   # piexif 只稳妥支持 jpeg；其它类型靠 mtime
    try:
        try:
            ex = piexif.load(path)
        except Exception:
            ex = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}, "thumbnail": None}
        s = dt.strftime("%Y:%m:%d %H:%M:%S").encode("ascii")
        ex.setdefault("Exif", {})
        ex.setdefault("0th", {})
        ex["Exif"][piexif.ExifIFD.DateTimeOriginal] = s
        ex["Exif"][piexif.ExifIFD.DateTimeDigitized] = s
        ex["0th"][piexif.ImageIFD.DateTime] = s
        if gps:
            lat, lng, alt = gps
            ex.setdefault("GPS", {})
            ex["GPS"][piexif.GPSIFD.GPSLatitudeRef] = "N" if lat >= 0 else "S"
            ex["GPS"][piexif.GPSIFD.GPSLatitude] = _deg_to_dms_rational(lat)
            ex["GPS"][piexif.GPSIFD.GPSLongitudeRef] = "E" if lng >= 0 else "W"
            ex["GPS"][piexif.GPSIFD.GPSLongitude] = _deg_to_dms_rational(lng)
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


# ====================================================================
# 5. 去重
# ====================================================================

def quick_sig(path, chunk=1 << 16):
    """文件签名：大小 + 头 64KB + 尾 64KB 的 md5。读得少又几乎不可能误撞，
       避免‘大小相同且开头相同’的不同文件被当成重复而丢弃。"""
    try:
        size = os.path.getsize(path)
        h = hashlib.md5()
        with open(path, "rb") as f:
            h.update(f.read(chunk))
            if size > chunk * 2:
                f.seek(-chunk, os.SEEK_END)
                h.update(f.read(chunk))
        return (size, h.hexdigest())
    except Exception:
        return ("ERR", os.path.abspath(path))   # 读失败：唯一 key，绝不参与去重


# ====================================================================
# 6. 主流程
# ====================================================================

def iter_media(root):
    """遍历所有媒体文件，顺带返回所在目录的 json 索引（缓存）。"""
    cache = {}
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath not in cache:
            cache[dirpath] = build_json_index(dirpath, filenames)
        jindex = cache[dirpath]
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if fn.lower().endswith(".json"):
                continue
            if ext in MEDIA_EXTS or ext == "":
                yield os.path.join(dirpath, fn), jindex


def is_album_folder(rel_dir):
    """判断顶层子目录是‘相册’还是‘年份库’。年份库 = 整段除一个年份外没有别的数字，
       语言无关：‘2020 年的照片’/‘Photos from 2020’/‘Fotos aus 2020’/‘2020’ 都算年份库。"""
    seg = rel_dir.split(os.sep)[0] if rel_dir else ""
    if not seg:
        return False
    if re.fullmatch(r"\D*(19|20)\d{2}\D*", seg):
        return False
    return True


def unique_path(dst):
    if not os.path.exists(dst):
        return dst
    base, ext = os.path.splitext(dst)
    i = 1
    while os.path.exists(f"{base}({i}){ext}"):
        i += 1
    return f"{base}({i}){ext}"


def main():
    ap = argparse.ArgumentParser(description="更简单好用的 Google Takeout 相册整理工具")
    ap.add_argument("takeout", help="Takeout 里 ‘Google 相册’ 那一层目录")
    ap.add_argument("--out", default=None, help="输出目录（默认 Takeout 同级 ‘Takeout_整理结果’）")
    ap.add_argument("--by", choices=["year", "month", "flat"], default="year")
    ap.add_argument("--move", action="store_true", help="移动而非复制")
    ap.add_argument("--in-place", action="store_true", help="不整理，只就地修正日期/EXIF")
    ap.add_argument("--exif", action="store_true", help="写入 EXIF 拍摄日期+GPS（需 piexif）")
    ap.add_argument("--tz", type=float, default=None,
                    help="EXIF 写入用的时区偏移(小时)，如 8；不传=本机时区")
    ap.add_argument("--backup", action="store_true",
                    help="--in-place 写 EXIF 前给 jpg 存一份 .bak")
    ap.add_argument("--albums", choices=["csv", "copy", "skip"], default="csv",
                    help="相册处理：csv=只记录归属(默认) / copy=重建相册文件夹 / skip=忽略")
    ap.add_argument("--delete-json", action="store_true", help="处理后删除原始 json（不可逆）")
    ap.add_argument("--dry-run", action="store_true", help="只预览不动手")
    args = ap.parse_args()

    global TZINFO
    if args.tz is not None:
        TZINFO = timezone(timedelta(hours=args.tz))

    root = os.path.abspath(args.takeout)
    if not os.path.isdir(root):
        sys.exit(f"找不到目录：{root}")

    if args.exif and not HAS_PIEXIF:
        print("⚠ 指定了 --exif 但未安装 piexif，EXIF 将跳过、只改 mtime。")
        print("  装一下就能写拍摄日期：  pip install piexif\n")

    out = args.out or os.path.join(os.path.dirname(root), "Takeout_整理结果")
    mode = "in-place" if args.in_place else ("move" if args.move else "copy")

    print(f"扫描中：{root}")
    print(f"模式：{mode}" + ("" if args.in_place else f"  →  输出：{out}")
          + f"  分组：{args.by}  EXIF：{'on' if (args.exif and HAS_PIEXIF) else 'off'}\n")

    items = list(iter_media(root))
    total = len(items)
    print(f"共发现 {total} 个媒体文件，开始配对……\n")

    seen_sig = {}          # 签名 -> 已保留文件的输出路径
    album_rows = []        # (源文件完整路径, 相册名)
    stat = {"json": 0, "exif": 0, "filename": 0, "folder": 0, "none": 0}
    dup_count = 0
    exif_written = 0
    mtime_fail = 0
    copy_fail = []         # (路径, 错误)
    unmatched = []         # (路径, 'folder'/'none') —— 没拿到精确日期，供排查
    done = 0

    for media_path, jindex in items:
        done += 1
        if done % 500 == 0 or done == total:
            print(f"  进度 {done}/{total}")

        name = os.path.basename(media_path)
        rel_dir = os.path.relpath(os.path.dirname(media_path), root)
        jpath = find_json_for(name, jindex)
        dt, src, gps = resolve_date(media_path, jpath)
        stat[src] += 1
        if src in ("folder", "none"):
            unmatched.append((media_path, src))

        # ---- 去重（in-place 模式不去重，只修日期）----
        if not args.in_place:
            sig = quick_sig(media_path)
            if sig in seen_sig:
                dup_count += 1
                if is_album_folder(rel_dir) and args.albums != "skip":
                    album_rows.append((seen_sig[sig], rel_dir.split(os.sep)[0]))
                continue

        # ---- 决定目标路径 ----
        if args.in_place:
            dst = media_path
        else:
            if args.by == "flat" or dt is None:
                sub = "" if dt else "未知日期"
            elif args.by == "year":
                sub = str(dt.year)
            else:
                sub = os.path.join(str(dt.year), f"{dt.year}-{dt.month:02d}")
            dst_dir = os.path.join(out, sub) if sub else out
            dst = unique_path(os.path.join(dst_dir, name))

        if args.dry_run:
            if not args.in_place:
                seen_sig[sig] = dst
            continue

        # ---- 落地文件 ----
        if not args.in_place:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                if mode == "move":
                    shutil.move(media_path, dst)
                else:
                    shutil.copy2(media_path, dst)
            except Exception as e:
                print(f"  ✗ 复制失败 {name}: {e}")
                copy_fail.append((media_path, str(e)))
                continue
            seen_sig[sig] = dst           # 复制前算的签名即可（内容相同）
            if is_album_folder(rel_dir) and args.albums != "skip":
                album_rows.append((dst, rel_dir.split(os.sep)[0]))

        # ---- 可选备份（仅 in-place 写 EXIF 前）----
        if args.backup and args.in_place and args.exif and HAS_PIEXIF \
                and os.path.splitext(dst)[1].lower() in (".jpg", ".jpeg"):
            try:
                if not os.path.exists(dst + ".bak"):
                    shutil.copy2(dst, dst + ".bak")
            except Exception:
                pass

        # ---- 写日期（必须先写 EXIF 再设 mtime：piexif 重写文件会把 mtime 重置成当前时间）----
        if dt:
            if args.exif and HAS_PIEXIF and apply_exif(dst, dt, gps):
                exif_written += 1
            if not apply_mtime(dst, dt):
                mtime_fail += 1

        # ---- 删 json ----
        if args.delete_json and jpath and os.path.exists(jpath):
            try:
                os.remove(jpath)
            except Exception as e:
                print(f"  ✗ 删 json 失败 {os.path.basename(jpath)}: {e}")

    # ---- 相册重建（copy）----
    if args.albums == "copy" and not args.in_place and not args.dry_run and album_rows:
        adir = os.path.join(out, "_相册")
        for srcp, album in album_rows:
            if srcp and os.path.exists(srcp):
                d = os.path.join(adir, album)
                os.makedirs(d, exist_ok=True)
                try:
                    shutil.copy2(srcp, unique_path(os.path.join(d, os.path.basename(srcp))))
                except Exception:
                    pass

    # ---- 相册归属 CSV ----
    if args.albums == "csv" and album_rows and not args.dry_run and not args.in_place:
        csv_path = os.path.join(out, "相册归属.csv")
        os.makedirs(out, exist_ok=True)
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["文件", "相册"])
            for srcp, album in album_rows:
                w.writerow([os.path.basename(srcp), album])
        print(f"\n相册归属已记录到：{csv_path}")

    # ---- 待核对清单（弱日期 / 复制失败）----
    report_dir = out if not args.in_place else os.path.dirname(root)
    if (unmatched or copy_fail) and not args.dry_run:
        try:
            os.makedirs(report_dir, exist_ok=True)
            rpt = os.path.join(report_dir, "待核对清单.csv")
            with open(rpt, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["文件", "情况"])
                for p, s in unmatched:
                    w.writerow([p, "弱日期(只能用文件夹年)" if s == "folder" else "完全无日期"])
                for p, e in copy_fail:
                    w.writerow([p, "复制失败: " + e])
            print(f"待核对清单已导出：{rpt}")
        except Exception as e:
            print("  (待核对清单导出失败:", e, ")")

    # ---- 报告 ----
    print("\n================ 完成 ================")
    print(f"媒体文件总数      : {total}")
    if not args.in_place:
        print(f"去重后保留        : {total - dup_count}")
        print(f"识别为重复跳过    : {dup_count}")
    print(f"日期来源  json    : {stat['json']}")
    print(f"          已有EXIF: {stat['exif']}")
    print(f"          文件名  : {stat['filename']}")
    print(f"          文件夹年: {stat['folder']}")
    print(f"          没找到  : {stat['none']}")
    if args.exif and HAS_PIEXIF:
        print(f"写入 EXIF 张数    : {exif_written}")
    if mtime_fail:
        print(f"修改时间写入失败  : {mtime_fail}")
    if copy_fail:
        print(f"复制失败          : {len(copy_fail)}")
    if args.dry_run:
        print("（--dry-run 预览，未真正改动任何文件）")
    print("=====================================")


if __name__ == "__main__":
    main()
