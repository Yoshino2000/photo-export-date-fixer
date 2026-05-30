# -*- coding: utf-8 -*-
"""
照片拍摄日期修复工具 —— 傻瓜交互入口
====================================
打包成 exe 后双击即用，无需安装 Python。跟着文字提示走：
  选 Google/iCloud → 拖入照片文件夹 → 选项 → 先预览 → 确认后真正执行。
底层复用 gpth_lite.py 与 icloud_fix.py 的全部逻辑。
"""
import os
import sys

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

import gpth_lite
import icloud_fix


def ask(prompt, default=None):
    s = input(prompt).strip().strip('"').strip("'").strip()
    return s if s else default


def yn(prompt, default=False):
    d = "Y/n" if default else "y/N"
    s = input(f"{prompt} ({d})：").strip().lower()
    if not s:
        return default
    return s in ("y", "yes", "是", "1", "好")


def get_folder():
    while True:
        p = ask("→ 把照片文件夹拖到这个窗口里、或粘贴完整路径后回车（直接回车=返回菜单）：")
        if not p:
            return None
        p = p.strip().strip('"').strip("'")
        if os.path.isdir(p):
            return p
        print("  ✗ 找不到这个文件夹，请再试一次。\n")


def run_module(mod, argv):
    """构造命令行参数后调用对应脚本的 main()，复用全部逻辑。"""
    old = sys.argv
    sys.argv = list(argv)
    try:
        mod.main()
    except SystemExit as e:
        if e.code:
            print(f"（已退出：{e.code}）")
    except Exception as e:
        print(f"\n✗ 处理出错：{e}")
    finally:
        sys.argv = old


def preview_then_run(mod, base_argv):
    """先用 --dry-run 预览，确认无误再真正执行。"""
    print("\n--------- 先预览一下（不会改动任何文件）---------")
    run_module(mod, base_argv + ["--dry-run"])
    if yn("\n上面的预览看起来没问题吗？现在【真正执行】并改动文件？", default=False):
        print("\n--------- 正式执行中 ---------")
        run_module(mod, base_argv)
        print("\n✓ 处理完成。")
    else:
        print("已取消，没有改动任何文件。")


def do_google():
    print("\n【Google 相册 Takeout】请选要处理的文件夹（通常叫 “Google 相册” 那一层）")
    folder = get_folder()
    if not folder:
        return
    print("\n怎么处理？")
    print("  [1] 原地修日期（不动文件位置，最快）")
    print("  [2] 复制整理成新文件夹（按年份分、去重，原始不动；需额外磁盘空间）")
    mode = ask("请输入 1 或 2（默认 1）：", "1")
    exif = yn("\n顺便写入 EXIF 拍摄日期吗？(对 jpg 有效)", default=True)
    base = ["gpth_lite", folder]
    if mode != "2":
        base.append("--in-place")
    if exif:
        base.append("--exif")
    preview_then_run(gpth_lite, base)


def do_icloud():
    print("\n【iCloud 导出】请选解压后的文件夹（里面应有 Photo Details*.csv）")
    folder = get_folder()
    if not folder:
        return
    exif = yn("\n顺便给缺日期的 jpg 写入 EXIF 拍摄日期吗？", default=True)
    base = ["icloud_fix", folder]
    if exif:
        base.append("--exif")
    preview_then_run(icloud_fix, base)


def main():
    while True:
        print("\n" + "=" * 50)
        print("        照片拍摄日期修复工具")
        print("   修复 Google 相册 Takeout / iCloud 导出 的照片日期")
        print("=" * 50)
        print("请选择照片来源：")
        print("  [1] Google 相册 Takeout（解压后的那个文件夹）")
        print("  [2] iCloud 导出（里面有 Photo Details.csv）")
        print("  [0] 退出")
        choice = ask("请输入数字后回车：")
        if choice == "1":
            do_google()
        elif choice == "2":
            do_icloud()
        elif choice in ("0", "q", "Q", None):
            break
        else:
            print("  没听懂，请输入 1 / 2 / 0。")
            continue
        input("\n按回车键回到菜单……")
    print("\n已退出。重要照片记得先留个备份哦，再见！")


if __name__ == "__main__":
    print("提示：动手前会先预览；重要照片建议先备份一份。")
    try:
        main()
    except KeyboardInterrupt:
        print("\n已中断。")
    except Exception as e:
        print("\n出错：", e)
    input("\n按回车键关闭窗口……")
