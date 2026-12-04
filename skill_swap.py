#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""技能替换 —— 修改《黄昏血族》存档里角色的两个血族技。

原理（已实测）：
  · 存档文件 = 0x100000 字节数据 + 16 字节 MD5(数据)
  · 角色技能槽结构：4×110000 + 6×(-1) + [技能1] + [技能2] + 4×110000
  · 改完重算 MD5，进游戏到训练场升级后生效

仅支持已实现的 12 个血族技（未启用技能缺数据，会失效）。

用法：
  GUI : python skill_swap.py
  CLI : python skill_swap.py --cli --show
        python skill_swap.py --cli --set 40600000,41800000
        python skill_swap.py --cli --list-backups
        python skill_swap.py --cli --restore <备份目录名>
"""
import argparse
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

TOOL_VERSION = '1.4'
REPO = "Lora0876/duskbloods-skill-unlock"

# 原生就有的 12 个血族技（其余 37 个需要装补丁才有数据）
NATIVE_ARTS = {40000000, 40100000, 40200000, 40600000, 40700000, 40800000,
               41500000, 41800000, 42600000, 43900000, 44400000, 44600000}
PATCHED_ARTS = set()

# 打完补丁的 regulation 会明显变大（原版约 490~560 KB，补丁版 1 MB 左右）
PATCH_MIN_SIZE = 600_000
RELEASES_URL = "https://github.com/%s/releases" % REPO
LATEST_API = "https://api.github.com/repos/%s/releases/latest" % REPO

DATA_LEN = 0x100000
MD5_LEN = 16

# 全部 49 个血族技（12 个原生实现 + 37 个由 regulation 补壳启用）
ARTS = [
    (40000000, "血刃"),
    (40100000, "瞬身"),
    (40200000, "维尔德的机枪"),
    (40300000, "腿刃"),
    (40400000, "哈比化翼"),
    (40500000, "荆棘墙"),
    (40600000, "恐龙化"),
    (40700000, "内卜拉消散"),
    (40800000, "导弹"),
    (40900000, "隐匿之影"),
    (41000000, "深渊潮汐"),
    (41100000, "甲壳形态"),
    (41200000, "智力之剑"),
    (41300000, "延伸复苏"),
    (41400000, "蓄雷"),
    (41500000, "人体火箭"),
    (41600000, "传心"),
    (41700000, "火风暴"),
    (41800000, "哈扬之光"),
    (41900000, "残影反击"),
    (42000000, "咆哮"),
    (42100000, "喷发"),
    (42300000, "停滞"),
    (42400000, "陨石"),
    (42500000, "魅惑之舞"),
    (42600000, "玛玛·纳塔"),
    (42700000, "斩断"),
    (42800000, "血泡炸弹"),
    (42900000, "强化复苏"),
    (43100000, "群鱼召唤"),
    (43200000, "迅庆"),
    (43300000, "强力踏地"),
    (43350000, "扇形踏地"),
    (43400000, "自伤强化"),
    (43500000, "死眼"),
    (43600000, "蝗虫王的柱子"),
    (43700000, "虫卷风"),
    (43800000, "念力投掷"),
    (43900000, "血刑柱"),
    (44000000, "远程念力投掷"),
    (44100000, "磁力攻击"),
    (44200000, "护墙"),
    (44300000, "剑舞"),
    (44400000, "暗月"),
    (44500000, "毒液喷射"),
    (44600000, "为我血而癫狂"),
    (45300000, "追踪石"),
    (45400000, "石之光束"),
    (45900000, "太阳光束"),
]
ART_NAME = dict(ARTS)
ART_IDS = {a for a, _ in ARTS}


def art_name(v):
    """技能显示名：支持原生 id、以及游戏会改写成的 id+1 变体。"""
    if v in ART_NAME:
        return ART_NAME[v]
    if (v - 1) in ART_NAME:
        return ART_NAME[v - 1] + "（+1 变体）"
    if 40_000_000 <= v < 50_000_000:
        return "未启用 %d" % v
    return "?"

# 技能槽签名：4×110000 + 6×(-1) + a1 + a2 + 4×110000
SIG_PREFIX = [110000] * 4 + [-1] * 6
SIG_SUFFIX = [110000] * 4
# 角色名在存档里的位置（实测：UTF-16、NUL 结尾、前面 4 字节为 0）
SAVE_NAME_OFF = 0x02271C
SAVE_NAME_MAX = 16


# ---------------------------------------------------------------- 角色名
_PROFILE_NAME_CACHE = {}


def _decode_pname(raw):
    if not raw:
        return None
    try:
        text = raw.decode("utf-8")
    except Exception:
        try:
            text = raw.decode("gbk")
        except Exception:
            return None
    text = text.strip()
    if not (1 <= len(text) <= 32):
        return None
    if not all(c.isprintable() for c in text):
        return None
    low = text.lower()
    if any(k in low for k in ("yuzu_", "savedata", "settings", "avatars", ".dat", ".bin", "http", "\\")):
        return None
    return text


def read_profile_name(pkg):
    """读 Switch 用户档案昵称（游戏里显示的角色名就是它）。

    nand/system/save/8000000000000010/su/avators/profiles.dat
    实测布局：0x10 用户ID / 0x30 u32 / 0x38 UTF-8 昵称（NUL 结尾）
    """
    if not pkg:
        return None
    key = str(pkg)
    if key in _PROFILE_NAME_CACHE:
        return _PROFILE_NAME_CACHE[key]
    found = None
    try:
        root = Path(pkg) / "local/players/rooms/user"
        for p in root.glob("*/nand/system/save/8000000000000010/su/avators/profiles.dat"):
            try:
                data = p.read_bytes()
            except Exception:
                continue
            for off in (0x38, 0x30, 0x40):
                if off + 2 <= len(data):
                    found = _decode_pname(data[off:off + 64].split(b"\x00")[0])
                    if found:
                        break
            if not found:
                import re as _re
                best = None
                for m in _re.finditer(rb"[\x20-\x7e\xc2-\xf4][\x20-\x7e\x80-\xbf]{1,40}", data):
                    cand = _decode_pname(m.group())
                    if cand and (best is None or len(cand) > len(best)):
                        best = cand
                found = best
            if found:
                break
    except Exception:
        found = None
    _PROFILE_NAME_CACHE[key] = found
    return found


def _read_wstr(data, off, maxchars=16):
    """读 UTF-16LE、NUL 结尾的定长字符串。"""
    out = []
    for i in range(maxchars):
        pos = off + i * 2
        if pos + 2 > len(data):
            break
        cp = struct.unpack_from("<H", data, pos)[0]
        if cp == 0:
            break
        ch = chr(cp)
        if not ch.isprintable():
            return None
        out.append(ch)
    if not out:
        return None
    return "".join(out)


def read_save_name(save_path):
    """从角色存档里读玩家名。

    实测布局（本机 TID 0400D1D02399A000）：
        0x022714  u32  (?)
        0x022718  00 00 00 00
        0x02271C  UTF-16LE 名字 + NUL      ← "hii"
        0x022724  另一段短字符串 + NUL     （不是名字）
    找不到固定位置时，就在附近扫「前 4 字节为 0 + NUL 结尾」的 UTF-16 串。
    """
    try:
        data = Path(save_path).read_bytes()
    except Exception:
        return None
    if len(data) < SAVE_NAME_OFF + SAVE_NAME_MAX * 2:
        return None
    payload = data[:DATA_LEN]

    name = _read_wstr(payload, SAVE_NAME_OFF, SAVE_NAME_MAX)
    if name and _looks_like_name(name):
        return name

    # 兜底：在 0x021800 - 0x024000 扫描
    lo, hi = 0x021800, min(0x024000, len(payload) - 32)
    best = None
    for off in range(lo, hi, 2):
        if payload[off - 4:off] != b"\x00\x00\x00\x00":
            continue
        cand = _read_wstr(payload, off, SAVE_NAME_MAX)
        if not cand or not _looks_like_name(cand):
            continue
        if payload[off + len(cand) * 2: off + len(cand) * 2 + 2] != b"\x00\x00":
            continue
        if best is None or len(cand) > len(best):
            best = cand
    return best


def _looks_like_name(text):
    if not text or not (1 <= len(text) <= SAVE_NAME_MAX):
        return False
    if not all(c.isprintable() for c in text):
        return False
    # 至少要有一个字母/数字/汉字，排除纯符号
    return any(c.isalnum() or "\u4e00" <= c <= "\u9fff" for c in text)


def char_display_name(save_path, pkg=None):
    """存档的显示名：优先存档内名字 -> Switch 档案昵称 -> 存档 userdataXXXX。"""
    slot = Path(save_path).name.split("_userdata")[-1]
    name = read_save_name(save_path)          # ① 存档里的玩家名（游戏内显示的就是它）
    if name:
        return name
    name = read_profile_name(pkg)             # ② Switch 用户档案昵称
    if name:
        return name
    return "存档 %s" % slot                   # ③ 兜底

HERE = Path(__file__).resolve().parent
CFG = HERE / "config.json"


# ---------------------------------------------------------------- 路径探测
def load_cfg():
    try:
        return json.loads(CFG.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_cfg(**kw):
    cfg = load_cfg()
    cfg.update({k: v for k, v in kw.items() if v is not None})
    try:
        CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _newest_save_mtime(pkg):
    """这个包里最新存档的修改时间（没有存档返回 0）。"""
    if not pkg:
        return 0
    root = Path(pkg) / "local/players/rooms/user"
    if not root.is_dir():
        return 0
    best = 0
    try:
        for f in root.glob("*/save/user/save/*/*/*/S______*_userdata0000"):
            sp = str(f)
            if "save-backup" in sp or "snap" in sp.lower():
                continue
            try:
                best = max(best, f.stat().st_mtime)
            except Exception:
                pass
    except Exception:
        pass
    return best


def find_package():
    """找游戏包：config -> 训练场工具 -> 常见目录；多个时优先「有存档、存档最新」的那个。"""
    cfg = load_cfg()
    cfg_root = cfg.get("cloud_root")
    if cfg_root and Path(cfg_root).exists():
        lazy = Path(cfg_root)
        if (lazy / "local/players/rooms/user").is_dir():
            return lazy

    cands = []
    try:  # 复用训练场工具的探测
        sys.path.insert(0, str(HERE / "tools"))
        import paths  # type: ignore
        p = paths.current_cloud()
        if p:
            cands.append(Path(p))
    except Exception:
        pass
    for base in (Path.home() / "Downloads", Path.home() / "Desktop", Path.home() / "Documents"):
        try:
            for p in base.glob("Duskbloods*/*"):
                if (p / "local/players/rooms/user").is_dir():
                    cands.append(p)
        except Exception:
            continue
        try:
            for p in base.glob("*/Duskbloods*/*"):
                if (p / "local/players/rooms/user").is_dir():
                    cands.append(p)
        except Exception:
            continue

    seen, uniq = set(), []
    for p in cands:
        try:
            key = str(p.resolve())
        except Exception:
            key = str(p)
        if key in seen:
            continue
        seen.add(key)
        uniq.append(p)
    if not uniq:
        return None
    # 优先有存档的；都有就取存档最新的
    scored = sorted(uniq, key=lambda p: (_newest_save_mtime(p), str(p)), reverse=True)
    best = scored[0]
    save_cfg(cloud_root=str(best))
    return best


def list_char_saves(pkg):
    """列出所有有数据的角色存档位：[(path, arts or None)]。"""
    if not pkg:
        return []
    root = Path(pkg) / "local/players/rooms/user"
    files = []
    for f in root.glob("*/save/user/save/*/*/*/S______*_userdata*"):
        sp = str(f)
        if "save-backup" in sp or "snap" in sp.lower():
            continue
        parent = f.parent.name
        if len(parent) != 16 or any(c not in "0123456789ABCDEFabcdef" for c in parent):
            continue
        files.append(f)
    seen, out = set(), []
    for f in files:
        try:
            st = f.stat()
        except Exception:
            continue
        if st.st_size != DATA_LEN + MD5_LEN:
            continue
        key = (f.name, st.st_mtime)
        try:
            payload = f.read_bytes()[:DATA_LEN]
        except Exception:
            continue
        if not any(payload):          # 全空 = 未使用的存档位
            continue
        _, arts = detect_arts(payload)
        out.append((f, arts))
    out.sort(key=lambda x: (x[0].name, str(x[0])))
    return out


def find_regulation(pkg):
    """找 BCAT 里的 regulation_nt_1_0.bin。"""
    if not pkg:
        return None
    root = Path(pkg) / "local/players/rooms/user"
    if not root.is_dir():
        return None
    hits = list(root.glob("*/nand/system/save/bcat/*/Regulation/regulation_nt_1_0.bin"))
    if not hits:
        return None
    hits.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    return hits[0]


def patch_installed(pkg):
    """判断技能补丁装了没（看 regulation 大小）。"""
    reg = find_regulation(pkg)
    if not reg:
        return None                      # 找不到文件
    try:
        return reg.stat().st_size >= PATCH_MIN_SIZE
    except Exception:
        return None


def pkg_ok(path):
    """判断一个目录像不像游戏包。"""
    if not path:
        return False
    d = Path(path)
    if not d.is_dir():
        return False
    if (d / "local/players/rooms/user").is_dir():
        return True
    if (d / "DuskbloodsCloud.exe").is_file():
        return True
    for name in ("02-启动游戏.cmd", "02-单人模式.cmd"):
        if (d / name).is_file():
            return True
    return False


def pkg_label(path):
    """下拉框里显示的文字：目录名 + 上级目录（用来区分同名的多份副本）。"""
    d = Path(path)
    parent = d.parent.name
    if parent and parent not in ("Downloads", "Desktop", "Documents", Path.home().name):
        return "%s   （%s）" % (d.name, parent)
    return d.name


def scan_packages(extra=None):
    """扫描常见位置里的游戏包，返回 [(label, path), ...]。"""
    roots = [Path.home() / "Downloads", Path.home() / "Desktop", Path.home() / "Documents"]
    for drive in ("C:/", "D:/", "E:/", "F:/"):
        d = Path(drive)
        if d.exists():
            roots += [d, d / "Games"]
    found = []
    seen = set()

    def add(path):
        try:
            path = str(Path(path).resolve())
        except Exception:
            return
        if path in seen or not pkg_ok(path):
            return
        seen.add(path)
        found.append((pkg_label(path), path))

    cfg_root = load_cfg().get("cloud_root")
    if cfg_root:
        add(cfg_root)
    if extra:
        add(extra)
    for root in roots:
        if not root.is_dir():
            continue
        try:
            dirs = list(root.glob("*")) + list(root.glob("*/*")) + list(root.glob("*/*/*"))
        except Exception:
            continue
        for d in dirs:
            if d.is_dir():
                add(d)
    return found


def pkg_ok(path):
    """判断一个目录像不像游戏包。"""
    if not path:
        return False
    d = Path(path)
    if not d.is_dir():
        return False
    if (d / "local/players/rooms/user").is_dir():
        return True
    if (d / "DuskbloodsCloud.exe").is_file():
        return True
    for name in ("02-启动游戏.cmd", "02-单人模式.cmd"):
        if (d / name).is_file():
            return True
    return False


def pkg_label(path):
    """下拉框里显示的文字：目录名 + 上级目录（用来区分同名的多份副本）。"""
    d = Path(path)
    parent = d.parent.name
    if parent and parent not in ("Downloads", "Desktop", "Documents", Path.home().name):
        return "%s   （%s）" % (d.name, parent)
    return d.name


def scan_packages(extra=None):
    """扫描常见位置里的游戏包，返回 [(label, path), ...]。"""
    roots = [Path.home() / "Downloads", Path.home() / "Desktop", Path.home() / "Documents"]
    for drive in ("C:/", "D:/", "E:/", "F:/"):
        d = Path(drive)
        if d.exists():
            roots += [d, d / "Games"]
    found = []
    seen = set()

    def add(path):
        try:
            path = str(Path(path).resolve())
        except Exception:
            return
        if path in seen or not pkg_ok(path):
            return
        seen.add(path)
        found.append((pkg_label(path), path))

    cfg_root = load_cfg().get("cloud_root")
    if cfg_root:
        add(cfg_root)
    if extra:
        add(extra)
    for root in roots:
        if not root.is_dir():
            continue
        try:
            dirs = list(root.glob("*")) + list(root.glob("*/*")) + list(root.glob("*/*/*"))
        except Exception:
            continue
        for d in dirs:
            if d.is_dir():
                add(d)
    return found


def find_save(pkg):
    """找 S______0000_userdata0000（取修改时间最新的；跳过备份/快照目录）。"""
    if not pkg:
        return None
    root = Path(pkg) / "local/players/rooms/user"
    cands = list(root.glob("*/save/user/save/**/S______0000_userdata0000"))
    if not cands:
        cands = list(root.glob("*/*/*/*/save/**/S______0000_userdata0000"))
    # 备份目录（save-backup-*）和快照（snap*）不能当成当前存档
    cands = [c for c in cands
             if "save-backup" not in str(c).lower() and "snap" not in str(c).lower()]
    if not cands:
        return None
    cands.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0]


# ---------------------------------------------------------------- 存档读写
def read_payload(path):
    raw = Path(path).read_bytes()
    if len(raw) != DATA_LEN + MD5_LEN:
        raise ValueError("存档大小异常（%d），不是已知格式" % len(raw))
    return raw[:DATA_LEN], raw[DATA_LEN:]


def md5_ok(payload, digest):
    return hashlib.md5(payload).digest() == digest


def write_payload(path, payload):
    Path(path).write_bytes(bytes(payload) + hashlib.md5(bytes(payload)).digest())


def u32s(payload, off, count):
    return [struct.unpack_from("<i", payload, off + i * 4)[0] for i in range(count)]


def detect_slot(payload):
    """返回技能槽偏移（两个 art id 的起始地址），找不到返回 None。"""
    prefix = struct.pack("<10i", *SIG_PREFIX)
    suffix = struct.pack("<4i", *SIG_SUFFIX)
    pos = payload.find(prefix)
    while pos >= 0:
        a = pos + 10 * 4
        if a + 8 + len(suffix) <= len(payload) and payload[a + 8:a + 8 + len(suffix)] == suffix:
            v1, v2 = struct.unpack_from("<ii", payload, a)
            if (v1 in ART_IDS or 40_000_000 <= v1 < 50_000_000) and \
               (v2 in ART_IDS or 40_000_000 <= v2 < 50_000_000 or v2 in (0, -1)):
                return a
        pos = payload.find(prefix, pos + 4)
    return None


def detect_arts(payload):
    a = detect_slot(payload)
    if a is None:
        return None, None
    v1, v2 = struct.unpack_from("<ii", payload, a)
    return a, (v1, v2)


def count_occurrences(payload, art_id):
    pat = struct.pack("<I", art_id)
    return sum(1 for i in range(0, DATA_LEN, 4) if payload[i:i + 4] == pat)


def replace_art(payload, old, new, only_slot=None, global_replace=True):
    """返回替换处数。"""
    n = 0
    if only_slot is not None:
        cur = struct.unpack_from("<i", payload, only_slot)[0]
        if cur == old:
            struct.pack_into("<i", payload, only_slot, new)
            n += 1
        cur2 = struct.unpack_from("<i", payload, only_slot + 4)[0]
        if cur2 == old:
            struct.pack_into("<i", payload, only_slot + 4, new)
            n += 1
    if global_replace:
        pat = struct.pack("<I", old)
        for i in range(0, DATA_LEN, 4):
            if payload[i:i + 4] == pat:
                if only_slot is not None and only_slot <= i < only_slot + 8:
                    continue  # 上面已处理
                struct.pack_into("<I", payload, i, new)
                n += 1
    return n


# ---------------------------------------------------------------- 备份
def save_root(path):
    p = Path(path).resolve()
    for _ in range(4):
        p = p.parent
    return p  # .../<hash>/  (包含 TID 目录的上级)


def backup_dir_of(path):
    # 备份放在 TID 目录的上一级，命名 save-backup-skill-*
    tid_dir = Path(path).resolve().parent
    return tid_dir.parent


def make_backup(path, tag="skill"):
    tid_dir = Path(path).resolve().parent
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = tid_dir.parent / ("save-backup-%s-%s" % (tag, stamp))
    dst.mkdir(parents=True, exist_ok=True)
    for f in tid_dir.iterdir():
        if f.is_file() and f.name.startswith("S______"):
            shutil.copyfile(f, dst / f.name)
    return dst


def list_backups(path):
    base = Path(path).resolve().parent.parent
    return sorted([d for d in base.glob("save-backup-*") if d.is_dir()], key=lambda d: d.name)


def restore_backup(path, name):
    tid_dir = Path(path).resolve().parent
    src = tid_dir.parent / name
    if not src.is_dir():
        raise FileNotFoundError("备份不存在：%s" % src)
    n = 0
    for f in src.iterdir():
        if f.is_file() and f.name.startswith("S______"):
            shutil.copyfile(f, tid_dir / f.name)
            n += 1
    return n


def find_launcher(pkg):
    """找包的启动脚本。"""
    if not pkg:
        return None
    base = Path(pkg)
    for name in ("02-启动游戏.cmd", "启动游戏.cmd", "01-启动游戏.cmd"):
        p = base / name
        if p.exists():
            return p
    for p in base.glob("*启动*.cmd"):
        return p
    return None


def kill_game():
    try:
        subprocess.run(["taskkill", "/IM", "lichii.exe", "/F"],
                       capture_output=True, timeout=15)
        return True
    except Exception:
        return False


def launch_game(pkg):
    p = find_launcher(pkg)
    if not p:
        raise FileNotFoundError("没找到游戏启动脚本（02-启动游戏.cmd）")
    os.startfile(str(p))  # 用系统默认方式打开 .cmd
    return p


def game_running():
    try:
        out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq lichii.exe"], capture_output=True, text=True).stdout
        return "lichii" in out.lower()
    except Exception:
        return False


# ---------------------------------------------------------------- 核心操作
def do_show(pkg=None):
    pkg = Path(pkg) if pkg else find_package()
    sv = find_save(pkg)
    if not sv:
        print("没找到存档：请确认游戏包路径")
        return 1
    payload, digest = read_payload(sv)
    a, arts = detect_arts(payload)
    print("游戏包:", pkg)
    print("存档:", sv)
    print("存档大小: OK | MD5 校验:", "通过" if md5_ok(payload, digest) else "不一致")
    if a is None:
        print("没找到技能槽（可能还没创建角色）")
        return 1
    print("技能槽偏移: 0x%X" % a)
    for i, v in enumerate(arts):
        print("  槽位%d: %-9d %s" % (i + 1, v, art_name(v)))
    print("\n各技能在存档中出现次数:")
    for aid, name in ARTS:
        print("  %-9d %-12s %d 处" % (aid, name, count_occurrences(payload, aid)))
    return 0


def do_set(pkg, arts_pair, global_replace=True, verbose=True):
    pkg = Path(pkg) if pkg else find_package()
    sv = find_save(pkg)
    if not sv:
        raise SystemExit("没找到存档")
    if game_running():
        raise SystemExit("游戏正在运行，请先关闭游戏再改存档（否则会被覆盖）")
    payload, digest = read_payload(sv)
    if not md5_ok(payload, digest):
        print("警告：存档 MD5 不一致（可能已被外部修改过），继续执行")
    offset, cur = detect_arts(payload)
    if offset is None:
        raise SystemExit("没找到技能槽")

    targets = tuple(cur[i] if arts_pair[i] is None else arts_pair[i] for i in range(2))
    if verbose:
        print("当前技能:", [(v, art_name(v)) for v in cur])
        print("目标技能:", [(v, art_name(v)) for v in targets])

    payload = bytearray(payload)
    changed = 0

    # 存档里技能 id 存了好几份镜像记录：
    #   · 槽位数组        offset / offset+4
    #   · equip 条目      前面 8 字节是 key（slot1 = -2139094999, slot2 = -2139094998），共两组
    #   · 其它列表        （已解锁列表之类，按"旧值→新值"兜底处理）
    # 先给每个出现位置算出它属于哪个槽，再统一改，避免 A<->B 互换时互相覆盖。
    KEY_SLOT1 = -2139094999
    KEY_SLOT2 = -2139094998

    def slot_of(pos):
        if pos == offset:
            return 1
        if pos == offset + 4:
            return 2
        if pos >= 4:
            key = struct.unpack_from("<i", payload, pos - 4)[0]
            if key == KEY_SLOT1:
                return 1
            if key == KEY_SLOT2:
                return 2
        return 0        # 其它镜像（按旧值→新值兜底）

    # 只改这几类位置（其余一律不动，尤其别碰 0xD4D60 的技能库存表）：
    #   ① 槽位数组 offset / offset+4
    #   ② 带 key 的「技能记录」条目（值本身就是技能 id 的那些）
    #      —— key 不固定（-2139094999 / -2139094967 都见过），而且记录可能比槽位数组旧，
    #         所以按「带 key + 值是技能 id」来认，不靠值匹配。
    KEY_MIN, KEY_MAX = -2_200_000_000, -2_000_000_000

    def key_before(pos):
        if pos < 4:
            return None
        k = struct.unpack_from("<i", payload, pos - 4)[0]
        return k if KEY_MIN <= k <= KEY_MAX else None

    # 收集所有技能记录
    recs = []                     # [(key, pos, value)]
    for i in range(0, DATA_LEN, 4):
        v = struct.unpack_from("<i", payload, i)[0]
        if not (40_000_000 <= v < 50_000_000):
            continue
        k = key_before(i)
        if k is None:
            continue
        recs.append((k, i, v))
    recs.sort()

    # 认 1 号 / 2 号的记录：
    #   ① 优先按「值 == 当前槽值」匹配（正常情况，同一条记录在两组里各有一份）
    #   ② 如果存档已经不一致（记录还是旧的技能），就按 key 分组：
    #      key 小的那组 = 1 号，下一组 = 2 号（实测 1 号 key 总比 2 号小）
    rec_sets = {1: [], 2: []}
    taken = set()
    for slot in (1, 2):
        for k, i, v in recs:
            if v == cur[slot - 1] and i not in taken:
                rec_sets[slot].append(i)
                taken.add(i)

    if not rec_sets[1] or not rec_sets[2]:
        keys = sorted({k for k, _i, _v in recs})
        groups = {}
        for k, i, v in recs:
            groups.setdefault(k, []).append(i)
        if len(keys) >= 2:
            rec_sets[1] = groups[keys[0]]
            rec_sets[2] = groups[keys[1]]
        elif len(keys) == 1:
            pos_list = groups[keys[0]]
            rec_sets[1] = pos_list[:1]
            rec_sets[2] = pos_list[1:2]

    # 组装改动计划
    plan = {}
    mismatch = False
    for slot in (1, 2):
        new = targets[slot - 1]
        pos = offset + (slot - 1) * 4
        if struct.unpack_from("<i", payload, pos)[0] != new:
            plan[pos] = new
        for rpos in rec_sets[slot]:
            old_rec = struct.unpack_from("<i", payload, rpos)[0]
            if old_rec != new:
                plan[rpos] = new
            if old_rec != cur[slot - 1]:
                mismatch = True

    if plan or targets != cur:
        # 槽位本身一定要写
        plan.setdefault(offset, targets[0])
        plan.setdefault(offset + 4, targets[1])

    if not global_replace:
        # 只改槽位
        plan = {offset: targets[0], offset + 4: targets[1]}

    if not plan:
        print("没有变化")
        return 0, None

    if mismatch and verbose:
        print("注意：存档里的技能记录和槽位数组不一致（记录是旧的），已按记录一起修正")
    if verbose:
        for slot in (1, 2):
            if cur[slot - 1] != targets[slot - 1]:
                print("替换 槽%d %d(%s) -> %d(%s)" % (
                    slot, cur[slot - 1], art_name(cur[slot - 1]),
                    targets[slot - 1], art_name(targets[slot - 1])))

    # 两步走：先全部写成唯一哨兵，再写成目标值（这样 A<->B 互换不会互相吃掉）
    sentinels = {}
    for k, pos in enumerate(sorted(plan)):
        sentinels[pos] = -1_000_000 - k
    for pos, tmp in sentinels.items():
        struct.pack_into("<i", payload, pos, tmp)
    for pos, tmp in sentinels.items():
        struct.pack_into("<i", payload, pos, plan[pos])
    changed = len(plan)

    # 自检：写回前确认槽位和记录都是目标值
    check = tuple(struct.unpack_from("<ii", payload, offset))
    if check != targets:
        raise SystemExit("内部错误：写入后槽位是 %s，期望 %s（已放弃写入，存档未改）" % (check, targets))
    for slot in (1, 2):
        for rpos in rec_sets[slot]:
            got = struct.unpack_from("<i", payload, rpos)[0]
            if got != targets[slot - 1]:
                raise SystemExit("内部错误：%d 号记录(0x%X)是 %s，期望 %s（已放弃写入）"
                                 % (slot, rpos, got, targets[slot - 1]))

    bk = make_backup(sv)
    write_payload(sv, payload)
    if verbose:
        print("已写入 %d 处。备份: %s" % (changed, bk))
        print("进游戏后去训练场升级/重进，让技能刷新。")
    return changed, bk


# ---------------------------------------------------------------- 检查更新
def parse_version(text):
    """'v1.1' / '1.1.0' / 'release-2.3' -> (1, 1, 0) 之类的元组。"""
    import re
    m = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not m:
        return (0, 0, 0)
    return tuple(int(x or 0) for x in m.groups())


def check_update(timeout=6, verbose=False):
    """查 GitHub 最新 Release。

    返回 dict: {status, latest, url, name, note}
      status: 'new' 有新版本 / 'latest' 已是最新 / 'offline' 没网 / 'error' 出错
    """
    import urllib.request

    info = {"status": "error", "latest": None, "url": RELEASES_URL, "name": "", "note": ""}
    req = urllib.request.Request(
        LATEST_API,
        headers={
            "User-Agent": "duskbloods-skill-unlock/%s" % TOOL_VERSION,
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except Exception as exc:                      # 没网 / 被墙 / 限流
        info["status"] = "offline"
        info["note"] = str(exc)[:120]
        if verbose:
            print("检查更新失败（可能是没网）：%s" % info["note"])
        return info

    tag = (data.get("tag_name") or data.get("name") or "").strip()
    info["latest"] = tag
    info["url"] = data.get("html_url") or RELEASES_URL
    info["name"] = data.get("name") or ""
    if parse_version(tag) > parse_version(TOOL_VERSION):
        info["status"] = "new"
    else:
        info["status"] = "latest"
    if verbose:
        if info["status"] == "new":
            print("发现新版本: %s（当前 v%s）\n  %s" % (tag, TOOL_VERSION, info["url"]))
        else:
            print("已是最新版本 v%s（远端最新 %s）" % (TOOL_VERSION, tag or "?"))
    return info


# ================================================================ GUI (Duskbloods 主题)
#
# 配色取自《黄昏血族》的美术方向：近黑底 / 血绯红 / 骨白 / 暗金
# （官网取不到时按游戏 UI 与宣传图的调子定；想微调只改下面这一组常量）
BG_DEEP = "#0b0a0c"      # 主背景（近黑）
BG_PANEL = "#141116"     # 面板
BG_FIELD = "#1c171d"     # 输入框 / 日志
BG_HOVER = "#241d24"
BORDER = "#3a2a2e"       # 边框（暗血红）
BLOOD = "#8e1b22"        # 主色：血绯红
BLOOD_HI = "#a8242c"     # 悬停
BLOOD_LO = "#5a1114"     # 按下
GOLD = "#c8a055"         # 暗金（标题/强调）
BONE = "#e9e2d4"         # 骨白（正文）
ASH = "#9a9187"          # 灰（次要文字）
OK = "#8fbf7a"
WARN = "#d08a3e"
ERR = "#c0392b"

FONT_UI = ("Microsoft YaHei UI", 10)
FONT_UI_B = ("Microsoft YaHei UI", 10, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 16, "bold")
FONT_MONO = ("Consolas", 9)


def _hex(rgb):
    return "#%02x%02x%02x" % rgb


def _mix(c1, c2, t):
    a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return _hex(tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3)))


def run_gui():
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog

    root = tk.Tk()
    root.title("黄昏血族 · 技能替换")
    root.configure(bg=BG_DEEP)
    root.geometry("880x560")
    root.minsize(760, 500)
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass
    # Windows 11：标题栏改成深色 + 与主界面同色（不支持的会静默失败）
    try:
        import ctypes
        root.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
        for attr in (20, 19):                      # DWMWA_USE_IMMERSIVE_DARK_MODE
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, attr, ctypes.byref(ctypes.c_int(1)), 4)
        cap = int(BG_DEEP[5:7], 16) | (int(BG_DEEP[3:5], 16) << 8) | (int(BG_DEEP[1:3], 16) << 16)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(   # DWMWA_CAPTION_COLOR (COLORREF = 0xBBGGRR)
            hwnd, 35, ctypes.byref(ctypes.c_int(cap)), 4)
        txt = int(BONE[5:7], 16) | (int(BONE[3:5], 16) << 8) | (int(BONE[1:3], 16) << 16)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(   # DWMWA_TEXT_COLOR
            hwnd, 36, ctypes.byref(ctypes.c_int(txt)), 4)
    except Exception:
        pass
    try:
        root.option_add("*Font", FONT_UI)
        root.option_add("*TCombobox*Listbox.background", BG_FIELD)
        root.option_add("*TCombobox*Listbox.foreground", BONE)
        root.option_add("*TCombobox*Listbox.selectBackground", BLOOD)
        root.option_add("*TCombobox*Listbox.selectForeground", BONE)
        root.option_add("*TCombobox*Listbox.font", FONT_UI)
        root.option_add("*insertBackground", GOLD)
    except Exception:
        pass

    # ---------------- ttk 样式
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except Exception:
        pass
    style.configure(".", background=BG_DEEP, foreground=BONE, fieldbackground=BG_FIELD,
                    bordercolor=BORDER, lightcolor=BORDER, darkcolor=BG_DEEP,
                    troughcolor=BG_PANEL, focuscolor=BLOOD, font=FONT_UI)
    style.configure("TCombobox", fieldbackground=BG_FIELD, background=BG_PANEL,
                    foreground=BONE, arrowcolor=GOLD, bordercolor=BORDER,
                    lightcolor=BG_PANEL, darkcolor=BG_PANEL, padding=4)
    style.map("TCombobox",
              fieldbackground=[("readonly", BG_FIELD), ("disabled", BG_PANEL)],
              foreground=[("readonly", BONE), ("disabled", ASH)],
              background=[("active", BG_HOVER), ("readonly", BG_PANEL)],
              bordercolor=[("focus", GOLD), ("active", GOLD)],
              arrowcolor=[("active", BONE)])
    style.configure("TFrame", background=BG_DEEP)
    style.configure("Panel.TFrame", background=BG_PANEL)
    style.configure("TLabel", background=BG_DEEP, foreground=BONE)
    style.configure("Panel.TLabel", background=BG_PANEL, foreground=BONE)
    style.configure("Ash.TLabel", background=BG_DEEP, foreground=ASH)
    style.configure("Gold.TLabel", background=BG_DEEP, foreground=GOLD)
    style.configure("Vertical.TScrollbar", background=BG_PANEL, troughcolor=BG_DEEP,
                    arrowcolor=ASH, bordercolor=BG_DEEP)

    # ---------------- 小控件工厂
    def panel(parent, **kw):
        f = tk.Frame(parent, bg=BG_PANEL, bd=0, highlightthickness=1,
                     highlightbackground=BORDER, **kw)
        return f

    def label(parent, text="", fg=BONE, bg=BG_DEEP, font=FONT_UI, **kw):
        return tk.Label(parent, text=text, fg=fg, bg=bg, font=font,
                        activebackground=bg, activeforeground=fg, **kw)

    def button(parent, text, command, kind="normal", width=None, **kw):
        if kind == "primary":
            bg, fg, hov = BLOOD, BONE, BLOOD_HI
        elif kind == "ghost":
            bg, fg, hov = BG_PANEL, ASH, BG_HOVER
        else:
            bg, fg, hov = BG_FIELD, BONE, BG_HOVER
        b = tk.Button(parent, text=text, command=command, bg=bg, fg=fg,
                      activebackground=BLOOD_LO if kind == "primary" else hov,
                      activeforeground=BONE, relief="flat", bd=0, font=FONT_UI_B,
                      padx=14, pady=6, cursor="hand2", highlightthickness=0,
                      width=width, **kw)
        b.bind("<Enter>", lambda _e: b.configure(bg=hov))
        b.bind("<Leave>", lambda _e: b.configure(bg=bg))
        return b

    def divider(parent, pady=3):
        tk.Frame(parent, bg=BORDER, height=1).pack(fill="x", pady=pady)

    # ---------------- 状态变量
    pkg_var = tk.StringVar(value=str(find_package() or ""))
    pkg_label_var = tk.StringVar(value="")
    pkg_map = {}
    info_var = tk.StringVar(value="")
    char_var = tk.StringVar(value="")
    char_map = {}
    log_text = None

    def log(msg):
        if log_text is None:
            return
        log_text.configure(state="normal")
        log_text.insert("end", msg + "\n")
        log_text.see("end")
        log_text.configure(state="disabled")

    def fill_pkg_box():
        """扫描游戏包并填进下拉框，选中当前那个。"""
        cur = pkg_var.get()
        items = scan_packages(extra=cur if cur else None)
        pkg_map.clear()
        labels = []
        for lb, path in items:
            # 同名标签加路径后缀，避免选错
            label = lb
            n = 2
            while label in pkg_map:
                label = "%s #%d" % (lb, n)
                n += 1
            pkg_map[label] = path
            labels.append(label)
        pkg_box["values"] = labels
        pick = None
        for lb, path in pkg_map.items():
            if cur and Path(path) == Path(cur):
                pick = lb
                break
        if pick is None and labels:
            pick = labels[0]
            pkg_var.set(pkg_map[pick])
        pkg_label_var.set(pick or "（没找到游戏包，点「浏览…」手动选）")
        pkg_hint.configure(text="  " + (pkg_map.get(pick, "") or ""))
        if len(labels) > 1:
            pkg_hint.configure(text="  " + (pkg_map.get(pick, "") or "") + "    （共 %d 个，可下拉切换）" % len(labels))

    def on_pkg_selected(_evt=None):
        path = pkg_map.get(pkg_label_var.get())
        if not path:
            return
        pkg_var.set(path)
        save_cfg(cloud_root=path)
        pkg_hint.configure(text="  " + path)
        refresh()

    def current_save():
        sel = char_var.get()
        if sel and sel in char_map:
            return Path(char_map[sel])
        p = Path(pkg_var.get()) if pkg_var.get() else None
        return find_save(p)

    # ---------------- 业务逻辑（与原版一致）
    def refresh():
        p = pkg_var.get()
        if p:
            save_cfg(cloud_root=p)
        # 补丁检测
        _check_patch(Path(p) if p else None)
        char_map.clear()
        char_box["values"] = []
        try:
            chars = list_char_saves(Path(p) if p else None)
        except Exception:
            chars = []
        labels = []
        for f, arts in chars:
            slot = f.name.split("_userdata")[-1]
            nm = char_display_name(f, Path(p) if p else None)
            lbl = nm if len(chars) == 1 else "%s（userdata%s）" % (nm, slot)
            labels.append(lbl)
            char_map[lbl] = str(f)
        char_box["values"] = labels
        if labels and char_var.get() not in labels:
            char_var.set(labels[0])
        sv = current_save()
        if not sv:
            info_var.set("✖ 没找到存档 —— 确认游戏包路径，或先进游戏创建角色")
            return
        try:
            payload, digest = read_payload(sv)
            a, arts = detect_arts(payload)
        except Exception as e:
            info_var.set("✖ 读取失败：%s" % e)
            return
        if a is None:
            info_var.set("▲ 存档正常，但没找到技能槽（先进游戏创角）")
            return
        info_var.set("✔ 角色 %s   存档 %s   技能槽 0x%X   MD5 %s\n    当前技能：%s / %s" % (
            char_display_name(sv, Path(p) if p else None), sv.name, a,
            "正常" if md5_ok(payload, digest) else "不一致",
            "%d %s" % (arts[0], art_name(arts[0])),
            "%d %s" % (arts[1], art_name(arts[1]))))
        vals = ["%d %s" % (a_, n) for a_, n in ARTS]
        for cb in combos:
            cb["values"] = ["（保持不变）"] + vals

    def _check_patch(pkg):
        """没装补丁就提示：37 个解锁技能会无效。"""
        state = patch_installed(pkg) if pkg else None
        cur_text = status_label.cget("text")
        if state is False:
            status_label.configure(
                fg=BLOOD_HI,
                text="⚠ 没检测到技能补丁：现在只有原生 12 个技能有效 —— "
                     "请先运行压缩包里的 install.ps1")
        elif state is None:
            status_label.configure(fg=WARN, text="⚠ 没找到 regulation（游戏包可能不完整）")
        elif cur_text.startswith("⚠"):
            status_label.configure(text="")

    def parse_cb(text):
        text = text.strip()
        if not text or text.startswith("（"):
            return None
        try:
            return int(text.split()[0])
        except Exception:
            return None

    def do_apply():
        global_replace = False      # 已不再做"全局替换"（会写坏技能库存表）
        arts2 = [parse_cb(cb.get()) for cb in combos]
        if arts2 == [None, None]:
            messagebox.showinfo("技能替换", "你还没选技能。先在上面两个下拉框里挑要设置的技能。")
            return
        sv = current_save()
        if not sv:
            messagebox.showerror("技能替换", "没找到存档")
            return
        if game_running():
            messagebox.showwarning("技能替换", "游戏正在运行，请先关闭游戏再改存档")
            return
        try:
            changed, bk = do_set(pkg_var.get(), arts2, global_replace=global_replace, verbose=False)
        except SystemExit as e:
            messagebox.showerror("技能替换", str(e))
            return
        except Exception as e:
            messagebox.showerror("技能替换", "失败：%s" % e)
            return
        log("✔ 应用完成：%d 处替换；备份 %s" % (changed, bk))
        # 立刻回读确认，避免"改了但显示不对"
        try:
            payload2, _ = read_payload(sv)
            _off2, arts2 = detect_arts(payload2)
            if arts2:
                log("  现在的技能：1号 = %s   2号 = %s" % (
                    "%d %s" % (arts2[0], art_name(arts2[0])),
                    "%d %s" % (arts2[1], art_name(arts2[1]))))
        except Exception:
            pass
        log("  进游戏去训练场升一次级（或重进训练场）让技能刷新。")
        result = ""
        try:
            payload2, _ = read_payload(sv)
            _off2, now_arts = detect_arts(payload2)
            if now_arts:
                result = "1号=%s   2号=%s" % (art_name(now_arts[0]), art_name(now_arts[1]))
        except Exception:
            pass
        refresh()
        status_label.configure(
            fg=OK,
            text="✔ 已应用（%d 处）%s  —— 进游戏升级技能后显示" % (changed, ("　" + result) if result else ""))

    def do_apply_launch():
        pkg = pkg_var.get()
        if game_running():
            if not messagebox.askyesno("技能替换", "游戏正在运行。\n强制关闭游戏并继续？（未保存的进度可能丢失）"):
                return
            kill_game()
            time.sleep(2)
        do_apply()
        if not messagebox.askyesno("技能替换", "已完成替换。\n现在启动游戏吗？\n\n（进游戏后去训练场升级/重进，技能才会刷新）"):
            return
        try:
            script = launch_game(pkg)
            log("✔ 已启动游戏：%s" % script.name)
        except Exception as e:
            messagebox.showerror("技能替换", "启动游戏失败：%s" % e)

    def do_backup():
        sv = current_save()
        if not sv:
            messagebox.showerror("技能替换", "没找到存档")
            return
        bk = make_backup(sv)
        log("✔ 已备份到：%s" % bk)
        status_label.configure(fg=OK, text="✔ 已备份存档：%s" % bk.name)

    def do_restore():
        sv = current_save()
        if not sv:
            messagebox.showerror("技能替换", "没找到存档")
            return
        bks = list_backups(sv)
        if not bks:
            messagebox.showinfo("技能替换", "没有找到备份")
            return
        win = tk.Toplevel(root)
        win.title("选择要恢复的备份")
        win.configure(bg=BG_DEEP)
        win.geometry("560x360")
        wrap = panel(win)
        wrap.pack(fill="both", expand=True, padx=12, pady=12)
        lb = tk.Listbox(wrap, font=FONT_MONO, bg=BG_FIELD, fg=BONE,
                        selectbackground=BLOOD, selectforeground=BONE,
                        bd=0, highlightthickness=0, activestyle="none")
        lb.pack(fill="both", expand=True, padx=8, pady=8)
        for d in reversed(bks):
            lb.insert("end", d.name)

        def do_it():
            sel = lb.curselection()
            if not sel:
                return
            name = lb.get(sel[0])
            try:
                n = restore_backup(sv, name)
                log("✔ 已从 %s 恢复 %d 个文件" % (name, n))
                win.destroy()
                refresh()
                status_label.configure(fg=OK, text="✔ 已恢复 %d 个文件：%s  —— 进游戏升级技能后显示" % (n, name))
            except Exception as e:
                messagebox.showerror("技能替换", "恢复失败：%s" % e)

        button(win, "恢复选中的备份", do_it, kind="primary").pack(pady=(0, 12))

    def do_check_update(silent=False):
        """后台线程查最新版本，回来后更新界面文字。"""
        if not silent:
            upd_label.configure(text="检查中…", fg=ASH)
            upd_btn.configure(state="disabled", text="检查中…")
            log("正在检查更新…")

        def worker():
            info = check_update()
            try:
                root.after(0, lambda: done(info))
            except Exception:
                pass

        def done(info):
            upd_btn.configure(state="normal", text="检查更新")
            st = info["status"]
            if st == "new":
                upd_label.configure(text="发现新版 %s" % info["latest"], fg=GOLD)
                upd_btn.configure(text="下载新版", command=lambda: open_release(info["url"]),
                                  bg=BLOOD, fg=BONE, activebackground=BLOOD_HI)
                log("★ 发现新版本 %s（当前 v%s）" % (info["latest"], TOOL_VERSION))
                log("  %s" % info["url"])
                if not silent:
                    if messagebox.askyesno("发现新版本",
                                           "发现新版本 %s（当前 v%s）。\n\n现在打开下载页吗？"
                                           % (info["latest"], TOOL_VERSION)):
                        open_release(info["url"])
            elif st == "latest":
                upd_label.configure(text="已是最新", fg=OK)
                if not silent:
                    log("已是最新版本 v%s（远端最新 %s）" % (TOOL_VERSION, info["latest"] or "?"))
                    messagebox.showinfo("检查更新", "已是最新版本 v%s。\n\n远端最新：%s"
                                        % (TOOL_VERSION, info["latest"] or "?"))
            else:
                upd_label.configure(text="检查失败", fg=WARN)
                if not silent:
                    log("检查更新失败（可能是没网或被限流）：%s" % info["note"])

        threading.Thread(target=worker, daemon=True).start()

    def open_release(url):
        import webbrowser
        try:
            webbrowser.open(url)
            log("已在浏览器打开：%s" % url)
        except Exception as exc:
            messagebox.showinfo("打开链接", "请手动访问：\n%s\n\n(%s)" % (url, exc))

    def pick_pkg():
        d = filedialog.askdirectory(title="选择游戏包目录（含 local/players/rooms/user 的那一层）")
        if not d:
            return
        if not pkg_ok(d):
            messagebox.showwarning(
                "选择游戏包",
                "这个文件夹看起来不是游戏包：\n\n%s\n\n"
                "请选含有 local\\players\\rooms\\user 或 DuskbloodsCloud.exe 的那一层。" % d)
            return
        pkg_var.set(d)
        save_cfg(cloud_root=d)
        fill_pkg_box()
        refresh()

    # ================= 布局 =================
    # 顶栏
    head = tk.Frame(root, bg=BG_DEEP)
    head.pack(fill="x", padx=16, pady=(14, 6))
    tk.Frame(head, bg=BLOOD, width=4, height=44).pack(side="left", padx=(0, 10))
    tcol = tk.Frame(head, bg=BG_DEEP)
    tcol.pack(side="left", fill="x", expand=True)
    label(tcol, "黄昏血族 · 技能替换", fg=GOLD, font=FONT_TITLE, anchor="w").pack(anchor="w")
    subtitle = tk.Frame(tcol, bg=BG_DEEP)
    subtitle.pack(anchor="w")
    label(subtitle, "THE DUSKBLOODS  ·  存档血族技替换（%d 个技能可选）  ·  v%s"
          % (len(ARTS), TOOL_VERSION), fg=ASH, font=("Microsoft YaHei UI", 9)).pack(side="left")
    ver_label = label(subtitle, "", fg=GOLD, font=("Microsoft YaHei UI", 9))
    ver_label.pack(side="left", padx=(10, 0))

    head_btns = tk.Frame(head, bg=BG_DEEP)
    head_btns.pack(side="right", padx=(10, 0))
    upd_label = label(head_btns, "", fg=ASH, font=("Microsoft YaHei UI", 9))
    upd_label.pack(side="left", padx=(0, 6))
    upd_btn = button(head_btns, "检查更新", lambda: do_check_update(silent=False), kind="ghost")
    upd_btn.pack(side="left")
    tk.Frame(root, bg=BORDER, height=1).pack(fill="x", padx=16)

    # 游戏包
    card1 = panel(root)
    card1.pack(fill="x", padx=16, pady=(10, 6))
    inner = tk.Frame(card1, bg=BG_PANEL)
    inner.pack(fill="x", padx=12, pady=10)
    label(inner, "游戏包", fg=ASH, bg=BG_PANEL, font=("Microsoft YaHei UI", 9)).grid(
        row=0, column=0, sticky="w", padx=(0, 8))
    pkg_box = ttk.Combobox(inner, textvariable=pkg_label_var, state="readonly",
                           font=("Microsoft YaHei UI", 9))
    pkg_box.grid(row=0, column=1, sticky="we", ipady=3)
    inner.columnconfigure(1, weight=1)
    button(inner, "浏览…", pick_pkg).grid(row=0, column=2, padx=(8, 4))
    button(inner, "重新检测", lambda: (fill_pkg_box(), refresh()), kind="ghost").grid(
        row=0, column=3)
    pkg_hint = label(card1, "", fg=ASH, bg=BG_PANEL, font=("Consolas", 8), anchor="w")
    pkg_hint.pack(fill="x", padx=14, pady=(0, 8))

    # 存档位
    card2 = panel(root)
    card2.pack(fill="x", padx=16, pady=6)
    inner2 = tk.Frame(card2, bg=BG_PANEL)
    inner2.pack(fill="x", padx=12, pady=10)
    label(inner2, "存档", fg=ASH, bg=BG_PANEL, font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 8))
    char_box = ttk.Combobox(inner2, textvariable=char_var, width=58, state="readonly")
    char_box.pack(side="left", fill="x", expand=True)
    button(inner2, "刷新", refresh, kind="ghost").pack(side="left", padx=(8, 0))

    # 技能选择
    card3 = panel(root)
    card3.pack(fill="x", padx=16, pady=6)
    label(card3, "选择要设置的技能", fg=GOLD, bg=BG_PANEL, font=FONT_UI_B).pack(
        anchor="w", padx=12, pady=(10, 2))
    label(card3, "只改你选的那几个；不改就留「（保持不变）」", fg=ASH, bg=BG_PANEL,
          font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=12)
    grid = tk.Frame(card3, bg=BG_PANEL)
    grid.pack(fill="x", padx=12, pady=(6, 10))
    combos = []
    for i in range(2):
        label(grid, "技能 %d" % (i + 1), fg=BONE, bg=BG_PANEL).grid(
            row=i, column=0, sticky="w", pady=4)
        cb = ttk.Combobox(grid, width=40, state="readonly",
                          values=["（保持不变）"] + ["%d %s" % (a_, n) for a_, n in ARTS])
        cb.set("（保持不变）")
        cb.grid(row=i, column=1, sticky="w", padx=(10, 0), pady=4)
        combos.append(cb)
    grid.columnconfigure(2, weight=1)

    gvar = tk.IntVar(value=0)   # 保留变量占位（全局替换已移除）

    # 按钮行
    btns = tk.Frame(root, bg=BG_DEEP)
    btns.pack(fill="x", padx=16, pady=(4, 8))
    button(btns, "应用替换", do_apply, kind="primary").pack(side="left")
    button(btns, "应用并进入游戏", do_apply_launch, kind="primary").pack(side="left", padx=8)
    button(btns, "备份存档", do_backup, kind="ghost").pack(side="left", padx=(8, 0))
    button(btns, "恢复备份…", do_restore, kind="ghost").pack(side="left", padx=8)

    # 底部提示
    hint = panel(root)
    hint.pack(fill="x", padx=16, pady=(2, 14))
    hrow = tk.Frame(hint, bg=BG_PANEL)
    hrow.pack(fill="x", padx=12, pady=10)
    tk.Frame(hrow, bg=BLOOD, width=3).pack(side="left", fill="y", padx=(0, 8))
    hcol = tk.Frame(hrow, bg=BG_PANEL)
    hcol.pack(side="left", fill="x", expand=True)
    label(hcol, "仅适用当前存档，切换后无效，技能升级后显示",
          fg=GOLD, bg=BG_PANEL, font=FONT_UI_B, anchor="w").pack(anchor="w")
    status_label = tk.Label(hcol, text="", fg=OK, bg=BG_PANEL,
                            font=("Microsoft YaHei UI", 9), anchor="w", justify="left")
    status_label.pack(anchor="w")

    pkg_box.bind("<<ComboboxSelected>>", on_pkg_selected)
    fill_pkg_box()
    refresh()
    # 启动时静默检查一次更新（不弹窗，只更新右上角）
    try:
        do_check_update(silent=True)
    except Exception:
        pass
    try:
        root.eval("tk::PlaceWindow . center")
    except Exception:
        pass
    root.mainloop()


# ---------------------------------------------------------------- CLI
def main():
    # 兼容 --set -1,41800000 这种以 - 开头的值
    argv = list(sys.argv[1:])
    fixed = []
    i = 0
    while i < len(argv):
        if argv[i] in ("--set", "--restore") and i + 1 < len(argv) and argv[i + 1].startswith("-") \
                and argv[i + 1] != "--":
            fixed.append(argv[i] + "=" + argv[i + 1])
            i += 2
        else:
            fixed.append(argv[i])
            i += 1
    sys.argv = [sys.argv[0]] + fixed
    ap = argparse.ArgumentParser(description="技能替换（黄昏血族存档血族技互换）")
    ap.add_argument("--cli", action="store_true")
    ap.add_argument("--pkg", default=None)
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--set", default=None, help="两个技能 id，逗号分隔；-1 表示不变")
    ap.add_argument("--no-global", action="store_true", help="只改技能槽，不全局替换")
    ap.add_argument("--list-chars", action="store_true", help="列出角色/存档位")
    ap.add_argument("--char", default=None, help="指定角色存档位，如 userdata0000")
    ap.add_argument("--launch", action="store_true", help="应用后启动游戏")
    ap.add_argument("--check-update", action="store_true", help="检查是否有新版本")
    ap.add_argument("--list-backups", action="store_true")
    ap.add_argument("--restore", default=None)
    args = ap.parse_args()

    if not args.cli:
        run_gui()
        return 0

    if args.check_update:
        return 0 if check_update(verbose=True)["status"] in ("new", "latest") else 1

    if args.show or not (args.set or args.list_backups or args.restore or args.list_chars):
        return do_show(args.pkg)
    pkg = Path(args.pkg) if args.pkg else find_package()
    if args.list_chars:
        for f, arts in list_char_saves(pkg):
            slot = f.name.split("_userdata")[-1]
            extra = ""
            if arts:
                extra = "  %s + %s" % (art_name(arts[0]), art_name(arts[1]))
            print("存档 %s（userdata%s）%s  (%s)" % (char_display_name(f, pkg), slot, extra, f))
        return 0
    sv = None
    if args.char:
        for f, _arts in list_char_saves(pkg):
            if args.char in f.name:
                sv = f
                break
        if sv is None:
            raise SystemExit("没找到角色存档位：%s（用 --list-chars 查看）" % args.char)
    else:
        sv = find_save(pkg)
    if not sv:
        raise SystemExit("没找到存档")
    if args.list_backups:
        for d in list_backups(sv):
            print(d.name)
        return 0
    if args.restore:
        n = restore_backup(sv, args.restore)
        print("已恢复 %d 个文件" % n)
        return 0
    pair = []
    for tok in args.set.split(","):
        tok = tok.strip()
        pair.append(None if tok in ("-1", "0", "") else int(tok))
    for v in pair:
        if v is not None and v not in ART_IDS:
            raise SystemExit("不支持技能 id：%s（只能用已实现的 12 个）" % v)
    do_set(args.pkg, pair, global_replace=not args.no_global)
    if args.launch:
        pkg = Path(args.pkg) if args.pkg else find_package()
        script = launch_game(pkg)
        print("已启动游戏：", script)
    return 0


if __name__ == "__main__":
    sys.exit(main() or 0)
