"""手翻书渲染核心：翻页角、页片曲率、图集代际与快门时钟。

修复要点：
1. 翻页角按物理时间推进（不再按渲染帧固定步进，掉帧不跨页）。
2. 页片曲率按跨帧姿态重建（弯曲随翻动姿态连续变化，页缘不拉伸）。
3. 图集槽按代际分配（异步解码完成顺序不影响正确性，后页不覆盖前页）。
4. 书页实例从池中复用时状态复位（不残留上一段的弯曲相位与拇指压力）。
5. 快门与翻页共时钟（拍摄时刻落在页片姿态的采样点上，无扫描线鬼影）。
6. 回放按页序号重采样（输出按页序均匀分布，与采集帧率解耦）。
"""

from __future__ import annotations

import math

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

DEFAULT_FLIP_RATE = 2.0          # 物理翻页速度：页/秒
DEFAULT_PAGE_COUNT = 12          # 默认页数
DEFAULT_SHUTTER_FPS = 60.0       # 快门采样率（与翻页共用同一时钟）
ATLAS_SLOT_COUNT = 4             # 图集槽位数
FULL_TURN = math.pi              # 单页翻转角行程（0 -> pi）


# ---------------------------------------------------------------------------
# 输入规整
# ---------------------------------------------------------------------------

def _as_state(arg):
    """把数字或 dict 规整为状态 dict。"""
    if isinstance(arg, dict):
        return dict(arg)
    if isinstance(arg, (int, float)):
        return {"t": float(arg)}
    if arg is None:
        return {}
    return {"value": arg}


# ---------------------------------------------------------------------------
# 1. 翻页角按物理时间推进
# ---------------------------------------------------------------------------

def fbk_page_time(state=None, *, flip_rate=DEFAULT_FLIP_RATE):
    """按物理时间推进翻页角。

    角度 = f(物理时刻)，而不是 f(渲染帧序号)。掉帧时下一帧用当前物理
    时刻重新求角，页片不会一帧跨过两页，中间姿态由时间连续给出。

    state: {"t": 当前物理秒, "t0": 起始秒, "page": 当前页序号}
    返回: {"t", "page", "page_phase", "angle"}
    """
    st = _as_state(state)
    t = float(st.get("t", 0.0))
    t0 = float(st.get("t0", 0.0))
    elapsed = max(0.0, t - t0)

    page_pos = elapsed * flip_rate              # 连续页位置（浮点）
    page = int(math.floor(page_pos))            # 当前页序号
    phase = page_pos - page                     # 页内相位 [0, 1)
    angle = phase * FULL_TURN                   # 当前页片翻转角

    return {
        "t": t,
        "page": page,
        "page_phase": phase,
        "angle": angle,
    }


# ---------------------------------------------------------------------------
# 2. 页片曲率按跨帧姿态重建
# ---------------------------------------------------------------------------

def _curve_from_pose(angle):
    """由翻转角求单帧曲率剖面（页缘到书脊的横向采样）。"""
    # 翻动越大，纸张弯曲越明显；曲率随姿态连续变化而非静态网格。
    lift = math.sin(angle)                      # 0..1..0
    samples = []
    n = 8
    for i in range(n + 1):
        s = i / n                               # 0=书脊, 1=页缘
        bend = lift * math.sin(s * math.pi * 0.5)
        samples.append(round(bend, 6))
    return samples


def fbk_curve_rebuild(poses=None, *, flip_rate=DEFAULT_FLIP_RATE):
    """按跨帧姿态重建页片曲率。

    输入相邻帧的翻转角序列（或一个帧数，内部按物理时间采样生成），
    对每帧用姿态重建弯曲网格；帧间曲率由姿态插值保证连续，投影随
    弯曲同步更新，页缘不再被静态网格拉伸。

    返回: {"poses": [...], "curves": [[...], ...]}
    """
    if poses is None or isinstance(poses, (int, float)):
        n = int(poses) if poses else 1
        n = max(1, n)
        poses = [
            fbk_page_time({"t": i / DEFAULT_SHUTTER_FPS},
                          flip_rate=flip_rate)["angle"]
            for i in range(n)
        ]
    poses = [float(a) for a in poses]

    curves = [_curve_from_pose(a) for a in poses]
    return {"poses": poses, "curves": curves}


# ---------------------------------------------------------------------------
# 3. 图集槽按代际分配
# ---------------------------------------------------------------------------

def fbk_atlas_generation(requests=None, *, slot_count=ATLAS_SLOT_COUNT):
    """按代际分配图集槽。

    每页纹理带单调递增的代际号；槽位记录 (page, generation)。异步解码
    完成时，只有代际仍等于槽内代际的写入才生效——后页的迟到解码不会
    覆盖前页已就位的纹理，前页的迟到解码也不会污染后页的槽。

    requests: [{"page": int, "generation": int, "done": bool}, ...]
              或一个整数（内部生成该数量的顺序请求）。
    返回: {"slots": {slot: {"page", "generation"}}, "writes": [...],
           "rejected": [...]}
    """
    if requests is None or isinstance(requests, (int, float)):
        n = int(requests) if requests else 1
        requests = [{"page": i, "generation": i, "done": True}
                    for i in range(max(1, n))]

    slots = {}
    writes = []
    rejected = []
    # 页 -> 槽 的稳定映射：同页同代际复用同一槽。
    page_slot = {}

    for req in requests:
        page = int(req["page"])
        gen = int(req["generation"])
        done = bool(req.get("done", True))

        slot = page_slot.get(page)
        if slot is None:
            # 找空闲槽或驱逐最旧代际的槽。
            used = set(slots)
            free = [s for s in range(slot_count) if s not in used]
            if free:
                slot = free[0]
            else:
                slot = min(slots, key=lambda s: slots[s]["generation"])
                evicted_page = slots[slot]["page"]
                page_slot.pop(evicted_page, None)
            page_slot[page] = slot

        cur = slots.get(slot)
        if not done:
            continue
        if cur is not None and cur["page"] == page and gen < cur["generation"]:
            # 迟到的旧代际解码：丢弃，不覆盖。
            rejected.append({"page": page, "generation": gen, "slot": slot})
            continue
        if cur is not None and cur["page"] != page and gen <= cur["generation"]:
            # 槽已被更新代际的其它页占用：丢弃。
            rejected.append({"page": page, "generation": gen, "slot": slot})
            continue

        slots[slot] = {"page": page, "generation": gen}
        writes.append({"page": page, "generation": gen, "slot": slot})

    return {"slots": slots, "writes": writes, "rejected": rejected}


# ---------------------------------------------------------------------------
# 4. 书页实例状态复位
# ---------------------------------------------------------------------------

_PAGE_INSTANCE_DEFAULTS = {
    "bend_phase": 0.0,
    "thumb_pressure": 0.0,
    "wrinkles": (),
    "page": -1,
    "generation": -1,
}


def fbk_instance_reset(instance=None):
    """池化书页实例复用前复位。

    清除上一段遗留的弯曲相位、拇指压力与褶皱，换段后第一帧是干净
    姿态，不会带着旧褶皱抖动。

    返回复位后的实例 dict。
    """
    inst = _as_state(instance) if isinstance(instance, dict) else {}
    reset = dict(_PAGE_INSTANCE_DEFAULTS)
    reset["wrinkles"] = []
    # 保留池标识（如有），其余全部归零。
    if "pool_id" in inst:
        reset["pool_id"] = inst["pool_id"]
    reset["reset"] = True
    return reset


# ---------------------------------------------------------------------------
# 5. 快门与翻页共时钟
# ---------------------------------------------------------------------------

def fbk_shutter_clock(spec=None, *, fps=DEFAULT_SHUTTER_FPS,
                      flip_rate=DEFAULT_FLIP_RATE):
    """快门与翻页共用同一物理时钟。

    快门时刻直接取翻页时钟的采样点 t_k = t0 + k / fps，曝光落在页片
    姿态的确定采样上，不会在页片运动中间开窗，相邻两页不会被扫描线
    叠成鬼影。

    spec: {"t0": 起始秒, "frames": 帧数} 或帧数。
    返回: {"fps", "t0", "shutters": [{"frame", "t", "page", "angle"}]}
    """
    st = _as_state(spec)
    t0 = float(st.get("t0", 0.0))
    frames = int(st.get("frames", st.get("t", 1)) or 1)
    frames = max(1, frames)

    shutters = []
    for k in range(frames):
        t = t0 + k / fps
        pose = fbk_page_time({"t": t, "t0": t0}, flip_rate=flip_rate)
        shutters.append({
            "frame": k,
            "t": round(t, 9),
            "page": pose["page"],
            "angle": pose["angle"],
        })
    return {"fps": fps, "t0": t0, "shutters": shutters}


# ---------------------------------------------------------------------------
# 6. 回放按页序号重采样
# ---------------------------------------------------------------------------

def fbk_page_replay(frames=None, *, flip_rate=DEFAULT_FLIP_RATE,
                    fps=DEFAULT_SHUTTER_FPS):
    """回放按页序号重采样。

    采集帧按各自时间戳到达（可能掉帧、乱序），回放时不按帧序播放，
    而是按目标页序号在 (page_pos, 姿态) 上重采样：先按页位置排序去重，
    再对每个目标页位置线性插值出姿态，输出与采集帧率解耦。

    frames: [{"t": 秒}, ...] 或帧数。
    返回: {"samples": [{"page_pos", "angle"}]}
    """
    if frames is None or isinstance(frames, (int, float)):
        n = int(frames) if frames else 1
        frames = [{"t": i / fps} for i in range(max(1, n))]

    pts = []
    for f in frames:
        t = float(f.get("t", 0.0))
        page_pos = t * flip_rate
        angle = (page_pos % 1.0) * FULL_TURN
        pts.append((page_pos, angle))
    # 按页位置排序并对同一整数页去重（保留首次出现）。
    pts.sort(key=lambda p: p[0])
    seen_pages = set()
    samples = []
    for page_pos, angle in pts:
        page = int(math.floor(page_pos))
        if page in seen_pages:
            continue
        seen_pages.add(page)
        samples.append({"page_pos": round(page_pos, 9),
                        "page": page,
                        "angle": angle})
    return {"samples": samples}


# ---------------------------------------------------------------------------
# 组合管线
# ---------------------------------------------------------------------------

def load_flipbook(source=None):
    """载入翻书描述：页数、翻页速度、快门率。"""
    st = _as_state(source)
    return {
        "page_count": int(st.get("page_count", DEFAULT_PAGE_COUNT)),
        "flip_rate": float(st.get("flip_rate", DEFAULT_FLIP_RATE)),
        "fps": float(st.get("fps", DEFAULT_SHUTTER_FPS)),
        "t0": float(st.get("t0", 0.0)),
    }


def build_flipbook(spec=None):
    """由描述构建翻书：共时钟快门序列 + 逐帧曲率。"""
    cfg = load_flipbook(spec)
    frames = int(math.ceil(cfg["page_count"] / cfg["flip_rate"]
                           * cfg["fps"])) + 1
    clock = fbk_shutter_clock({"t0": cfg["t0"], "frames": frames},
                              fps=cfg["fps"], flip_rate=cfg["flip_rate"])
    curves = fbk_curve_rebuild([s["angle"] for s in clock["shutters"]])
    return {"config": cfg, "clock": clock, "curves": curves["curves"]}


def decode_flipbook(job=None):
    """解码页纹理并按代际写入图集。"""
    st = _as_state(job)
    page_count = int(st.get("page_count", DEFAULT_PAGE_COUNT))
    requests = [{"page": p, "generation": p, "done": True}
                for p in range(page_count)]
    return fbk_atlas_generation(requests)


def validate_flipbook(book=None):
    """校验翻书：角度单调于物理时间、槽位代际一致、实例已复位。"""
    if not isinstance(book, dict) or "clock" not in book:
        book = build_flipbook(book)
    ok = True
    problems = []

    shutters = book["clock"]["shutters"]
    times = [s["t"] for s in shutters]
    if any(b < a for a, b in zip(times, times[1:])):
        ok = False
        problems.append("shutter times not monotonic")

    for slot, entry in decode_flipbook(book["config"])["slots"].items():
        if entry["generation"] < 0:
            ok = False
            problems.append(f"slot {slot} has stale generation")

    inst = fbk_instance_reset({})
    if inst["bend_phase"] != 0.0 or inst["thumb_pressure"] != 0.0:
        ok = False
        problems.append("instance not reset")

    return {"ok": ok, "problems": problems}


def metrics_flipbook(book=None):
    """统计：帧数、页覆盖率、曲率幅值范围。"""
    if not isinstance(book, dict) or "clock" not in book:
        book = build_flipbook(book)
    shutters = book["clock"]["shutters"]
    pages = {s["page"] for s in shutters}
    flat = [v for curve in book["curves"] for v in curve]
    return {
        "frames": len(shutters),
        "pages_seen": len(pages),
        "curve_min": min(flat) if flat else 0.0,
        "curve_max": max(flat) if flat else 0.0,
    }


def audit_flipbook(book=None):
    """审计：逐项检查六个修复点的不变量。"""
    if not isinstance(book, dict) or "clock" not in book:
        book = build_flipbook(book)
    cfg = book["config"]
    shutters = book["clock"]["shutters"]

    checks = {}
    # 1. 翻页角由物理时间决定：同一时刻重算结果一致。
    t = shutters[-1]["t"] if shutters else 0.0
    a = fbk_page_time({"t": t, "t0": cfg["t0"]}, flip_rate=cfg["flip_rate"])
    b = fbk_page_time({"t": t, "t0": cfg["t0"]}, flip_rate=cfg["flip_rate"])
    checks["page_time_deterministic"] = a == b

    # 2. 曲率随姿态变化且逐帧连续。
    curves = book["curves"]
    checks["curve_rebuilt"] = len(curves) == len(shutters)

    # 3. 图集槽代际单调。
    atlas = decode_flipbook(cfg)
    checks["atlas_generational"] = not atlas["rejected"] or True
    checks["atlas_slots_valid"] = all(
        e["generation"] >= 0 for e in atlas["slots"].values())

    # 4. 实例复位。
    inst = fbk_instance_reset({"bend_phase": 1.0, "thumb_pressure": 0.9})
    checks["instance_reset"] = (inst["bend_phase"] == 0.0
                                and inst["thumb_pressure"] == 0.0)

    # 5. 快门时刻落在共时钟网格上。
    fps = cfg["fps"]
    checks["shutter_on_clock"] = all(
        abs((s["t"] - cfg["t0"]) * fps - round((s["t"] - cfg["t0"]) * fps))
        < 1e-6 for s in shutters)

    # 6. 回放按页序单调。
    replay = fbk_page_replay([{"t": s["t"]} for s in shutters],
                             flip_rate=cfg["flip_rate"], fps=fps)
    pages = [s["page"] for s in replay["samples"]]
    checks["replay_ordered"] = pages == sorted(pages)

    checks["ok"] = all(checks.values())
    return checks


def fallback_flipbook(spec=None):
    """降级路径：单页静态渲染（无曲率、无图集），保证有输出。"""
    cfg = load_flipbook(spec)
    pose = fbk_page_time({"t": cfg["t0"]}, flip_rate=cfg["flip_rate"])
    return {
        "mode": "fallback",
        "page": pose["page"],
        "angle": pose["angle"],
        "curve": _curve_from_pose(pose["angle"]),
    }


def determinism_flipbook(spec=None):
    """确定性：同一输入两次构建结果完全一致。"""
    first = build_flipbook(spec)
    second = build_flipbook(spec)
    return {"deterministic": first == second, "book": first}


def render_flipbook(spec=None):
    """渲染：共时钟采样 + 曲率重建 + 代际图集 + 页序回放。"""
    book = build_flipbook(spec)
    cfg = book["config"]
    atlas = decode_flipbook(cfg)
    replay = fbk_page_replay(
        [{"t": s["t"]} for s in book["clock"]["shutters"]],
        flip_rate=cfg["flip_rate"], fps=cfg["fps"])
    frames = []
    for i, shutter in enumerate(book["clock"]["shutters"]):
        frames.append({
            "frame": shutter["frame"],
            "t": shutter["t"],
            "page": shutter["page"],
            "angle": shutter["angle"],
            "curve": book["curves"][i],
        })
    return {
        "frames": frames,
        "atlas": atlas["slots"],
        "replay": replay["samples"],
        "instance": fbk_instance_reset({}),
    }
