"""Generate a small, fully synthetic motion-study clip for ActionCut's self-test.

This is deliberately labelled "SYNTHETIC DEMO" on screen.  It is not user
footage and exists only to exercise analysis, planning, rendering, review and
Jianying draft integration without touching personal media.
"""

from __future__ import annotations

import argparse
import math
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


W, H, FPS, DUR = 1280, 720, 30, 36.0
FLOOR = 570

COL = {
    "cyan": (56, 217, 230),
    "amber": (255, 180, 84),
    "rose": (251, 120, 145),
    "text": (238, 247, 255),
    "muted": (164, 189, 210),
    "leg": (142, 184, 223),
    "leg_dark": (92, 132, 171),
    "skin": (244, 198, 169),
    "shoe": (232, 241, 250),
    "hair": (27, 35, 53),
    "jacket": (255, 139, 67),
    "jacket_dark": (200, 86, 43),
    "star": (255, 213, 105),
}

EVENTS = [
    dict(id="E001", start=0.0, end=4.0, role="redundant", importance=1,
         hud="开场空镜", sub="只有灯光和背景，没有人物信息",
         description="开场空镜：舞台灯光亮起，画面中无人物，未发生有效动作。",
         flags=["empty_shot", "idle"], confidence=0.99),
    dict(id="E002", start=4.0, end=7.0, role="ordinary", importance=3,
         hud="步入光区", sub="从左侧走入光区，在中央站定",
         description="主角从左侧步入光区，走到舞台中央并站定，完成入场过程。",
         flags=["walk_in"], confidence=0.96),
    dict(id="E003", start=7.0, end=10.5, role="important", importance=5,
         hud="举星亮相", sub="屈肘抬臂，把星芒举过头顶",
         description="主角抬起右臂，把金色星芒举过头顶并稳住，完成标志性亮相动作。",
         flags=["key_action", "peak"], confidence=0.98),
    dict(id="E004", start=10.5, end=15.5, role="redundant", importance=1,
         hud="原地等待", sub="左右张望、轻点脚尖，没有新信息",
         description="主角放下手臂，在原地左右张望并轻点脚尖等待约五秒，无新增事件。",
         flags=["waiting", "idle"], confidence=0.97),
    dict(id="E005", start=15.5, end=19.5, role="ordinary", importance=3,
         hud="助跑", sub="向右加速跑向起跳点",
         description="主角从舞台中央向右助跑，连续迈步经过两处地面标记，抵达起跳位置。",
         flags=["approach", "run"], confidence=0.95),
    dict(id="E006", start=19.5, end=22.5, role="important", importance=5,
         hud="腾空抓星", sub="腾空接住星芒，屈膝缓冲落地",
         description="主角下蹲蓄力后高高跃起，在空中伸出双臂接住星芒，随后屈膝缓冲落地。",
         flags=["key_action", "peak", "jump"], confidence=0.98),
    dict(id="E007", start=22.5, end=28.0, role="redundant", importance=2,
         hud="反复蹲起", sub="两次弯腰检查鞋带，重复无推进",
         description="主角把星芒放到一旁，先后两次下蹲检查鞋带又站起，动作重复、没有情节推进。",
         flags=["repetition", "reset"], confidence=0.93),
    dict(id="E008", start=28.0, end=32.0, role="important", importance=5,
         hud="高举定格", sub="拾起星芒举高，保持亮相定格",
         description="主角从脚边拾起星芒，伸展右臂将它高高举起，随后保持亮相定格。",
         flags=["key_action", "climax"], confidence=0.98),
    dict(id="E009", start=32.0, end=36.0, role="ordinary", importance=3,
         hud="转身离场", sub="把星芒握在身侧，向左离场",
         description="主角放下星芒握在身侧，转身向左步行离开灯光区域，结束表演。",
         flags=["exit", "walk_off"], confidence=0.95),
]


def _font(size: int, bold: bool = False):
    names = ["msyhbd.ttc" if bold else "msyh.ttc", "segoeuib.ttf" if bold else "segoeui.ttf"]
    for name in names:
        for base in (r"C:\Windows\Fonts", "/usr/share/fonts/truetype/dejavu", "/System/Library/Fonts"):
            try:
                return ImageFont.truetype(str(Path(base) / name), size)
            except OSError:
                pass
    return ImageFont.load_default()


F_LABEL = _font(44, True)
F_SUB = _font(21)
F_SMALL = _font(15, True)
F_SMALL2 = _font(15)
F_TIME = _font(23, True)


def background() -> Image.Image:
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    base = np.zeros((H, W, 3), dtype=np.float32)
    horizon = 480.0
    t = np.clip(yy / horizon, 0, 1)
    top, mid = np.array([7, 13, 30], np.float32), np.array([17, 24, 52], np.float32)
    for i in range(3):
        base[..., i] = top[i] + (mid[i] - top[i]) * t
    glow1 = np.exp(-(((xx - 290) / 390) ** 2 + ((yy - 300) / 280) ** 2))
    glow2 = np.exp(-(((xx - 970) / 360) ** 2 + ((yy - 350) / 290) ** 2))
    base[..., 0] += glow1 * 4 + glow2 * 26
    base[..., 1] += glow1 * 26 + glow2 * 11
    base[..., 2] += glow1 * 46 + glow2 * 22
    floor_t = np.clip((yy - horizon) / (H - horizon), 0, 1)
    base[..., 0] += floor_t * 4
    base[..., 1] += floor_t * 6
    base[..., 2] += floor_t * 15
    rng = np.random.default_rng(11)
    for _ in range(75):
        sx, sy = int(rng.integers(10, W - 10)), int(rng.integers(12, 455))
        b = float(rng.uniform(35, 105))
        base[sy - 1:sy + 2, sx - 1:sx + 2, :] += np.array([b * .45, b * .75, b], np.float32) * .43
    image = Image.fromarray(np.uint8(np.clip(base, 0, 255)), "RGB")
    d = ImageDraw.Draw(image)
    d.line((0, int(horizon), W, int(horizon)), fill=(51, 77, 105), width=2)
    for bx in range(-260, W + 300, 145):
        d.line((640 + (bx - 640) * .12, horizon, bx, H), fill=(35, 65, 91), width=1)
    for fy in (515, 555, 606, 667):
        d.line((0, fy, W, fy), fill=(42, 70, 96), width=1)
    d.ellipse((300, 529, 980, 650), outline=(43, 117, 139), width=2)
    d.ellipse((454, 545, 826, 620), outline=(31, 79, 100), width=2)
    for mx in (650, 760):
        d.rounded_rectangle((mx - 26, 586, mx + 26, 596), radius=4, fill=(50, 140, 160))
    return image


BG = background()


def lerp(a, b, p):
    return a + (b - a) * p


def smooth(a, b, p):
    q = min(1.0, max(0.0, (p - a) / (b - a)))
    return q * q * (3 - 2 * q)


def limb(d, pts, color, width):
    d.line([(int(x), int(y)) for x, y in pts], fill=color, width=width, joint="curve")
    rad = width // 2
    for px, py in pts:
        d.ellipse((px - rad, py - rad, px + rad, py + rad), fill=color)


def star_points(cx, cy, r_out=30, r_in=13, rotation=-math.pi / 2):
    pts = []
    for i in range(10):
        a = rotation + i * math.pi / 5
        r = r_out if i % 2 == 0 else r_in
        pts.append((cx + math.cos(a) * r, cy + math.sin(a) * r))
    return pts


def draw_star(d, cx, cy, scale=1.0, glow=1.0):
    cx, cy = float(cx), float(cy)
    for r, color in ((48 * scale, (76, 63, 31)), (38 * scale, (135, 103, 38)), (31 * scale, (214, 157, 51))):
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)
    pts = star_points(cx, cy, 30 * scale, 12.5 * scale)
    d.polygon(pts, fill=COL["star"], outline=(255, 241, 186))
    if glow > .7:
        d.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=(255, 247, 211))


def body_base(d, x, foot_y, bob=0.0, lean=0.0):
    hip_y = foot_y - 124 + bob
    sh_y = hip_y - 82
    shx = x + lean
    return (
        (shx - 35, sh_y + 5), (shx + 35, sh_y + 5), (shx + 32, sh_y + 42),
        (x + 28, hip_y + 6), (x - 28, hip_y + 6), (shx - 32, sh_y + 42),
    ), (x, hip_y), (shx, sh_y), (shx, sh_y - 39)


def draw_head(d, hx, hy, look=0.0, tilt=0.0):
    d.ellipse((hx - 28 + look, hy - 29, hx + 28 + look, hy + 31), fill=COL["skin"])
    d.pieslice((hx - 31 + look, hy - 36, hx + 29 + look, hy + 21), 185, 345, fill=COL["hair"])
    d.ellipse((hx - 20 + look - tilt, hy - 27, hx - 5 + look - tilt, hy - 6), fill=COL["hair"])
    eye = COL["hair"]
    d.ellipse((hx - 11 + look + tilt, hy + 1, hx - 6 + look + tilt, hy + 7), fill=eye)
    d.ellipse((hx + 7 + look + tilt, hy + 1, hx + 12 + look + tilt, hy + 7), fill=eye)
    d.arc((hx - 7 + look + tilt, hy + 9, hx + 10 + look + tilt, hy + 21), 15, 165, fill=(123, 76, 72), width=2)


def draw_torso(d, torso, scarf=True):
    d.polygon(torso, fill=COL["jacket"])
    # subtle jacket highlight and zip
    pts = torso
    d.line([(int(pts[0][0] + 5), int(pts[0][1] + 8)), (int(pts[5][0] + 5), int(pts[5][1] + 24))],
           fill=(255, 178, 107), width=4)
    midx = (pts[0][0] + pts[1][0]) / 2
    d.line((int(midx), int(pts[0][1] + 8), int(midx), int(pts[3][1] - 1)), fill=(222, 112, 53), width=3)
    if scarf:
        d.rounded_rectangle((int(midx - 26), int(pts[0][1] + 1), int(midx + 26), int(pts[0][1] + 14)), radius=6,
                            fill=COL["cyan"])


def draw_stand(d, x, foot_y, t=0.0, arms="down", lean=0.0, bob_amp=3.0, star=None, head_look=None):
    bob = bob_amp * math.sin(t * 2 * math.pi * 0.72)
    torso, hip, sh, head = body_base(d, x, foot_y, bob=bob, lean=lean)
    hx, hy = head
    if head_look is not None:
        hx += head_look
    # legs
    limb(d, [(hip[0] - 15, hip[1]), (x - 22, foot_y - 63 + bob * .3), (x - 25, foot_y - 13)], COL["leg"], 25)
    limb(d, [(hip[0] + 15, hip[1]), (x + 22, foot_y - 63 + bob * .3), (x + 25, foot_y - 13)], COL["leg"], 25)
    d.rounded_rectangle((int(x - 42), int(foot_y - 15), int(x - 4), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    d.rounded_rectangle((int(x + 4), int(foot_y - 15), int(x + 44), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    # left arm down
    limb(d, [(sh[0] - 32, sh[1] + 11), (x - 51, hip[1] - 38), (x - 46, hip[1] + 1)], COL["jacket_dark"], 21)
    d.ellipse((x - 57, hip[1] - 10, x - 34, hip[1] + 14), fill=COL["skin"])
    if arms == "down":
        limb(d, [(sh[0] + 32, sh[1] + 11), (x + 51, hip[1] - 38), (x + 46, hip[1] + 1)], COL["jacket"], 21)
        d.ellipse((x + 34, hip[1] - 10, x + 57, hip[1] + 14), fill=COL["skin"])
    draw_torso(d, torso)
    d.line((sh[0], sh[1] - 3, hx, hy + 24), fill=COL["skin"], width=16)
    draw_head(d, hx, hy, look=(0 if head_look is None else head_look), tilt=0)


def draw_walk(d, x, foot_y, phase, moving_right=True, star=False, carry=False):
    bob = 2.0 * abs(math.sin(phase))
    direction = 1 if moving_right else -1
    torso, hip, sh, head = body_base(d, x, foot_y, bob=bob, lean=direction * 4)
    stride = math.sin(phase) * direction
    # feet swing opposite each other
    for side, sw in ((-1, stride), (1, -stride)):
        lift = max(0.0, sw) * 18
        kx = x + side * 16 + sw * 15
        ky = foot_y - 65 + bob * .3 - lift * .45
        fx = x + side * 10 + sw * 36
        fy = foot_y - 15 - lift
        limb(d, [(hip[0] + side * 15, hip[1]), (kx, ky), (fx, fy)], COL["leg"] if side > 0 else COL["leg_dark"], 25)
        d.rounded_rectangle((int(fx - 21), int(fy - 2), int(fx + 22), int(fy + 16)), radius=8, fill=COL["shoe"])
    arm_swing = stride * 30
    limb(d, [(sh[0] - 31, sh[1] + 10), (x - 49 - arm_swing, hip[1] - 38), (x - 45 - arm_swing, hip[1] + 2)],
         COL["jacket_dark"], 21)
    d.ellipse((x - 56 - arm_swing, hip[1] - 10, x - 33 - arm_swing, hip[1] + 14), fill=COL["skin"])
    draw_torso(d, torso)
    d.line((sh[0], sh[1] - 3, head[0], head[1] + 24), fill=COL["skin"], width=16)
    draw_head(d, head[0], head[1], look=direction * 4)
    if star:
        draw_star(d, x + 53 + arm_swing * 0.2, hip[1] + 2, .55)
    limb(d, [(sh[0] + 32, sh[1] + 10), (x + 51 + arm_swing, hip[1] - 38), (x + 47 + arm_swing, hip[1] + 2)],
         COL["jacket"], 21)
    d.ellipse((x + 34 + arm_swing, hip[1] - 10, x + 58 + arm_swing, hip[1] + 14), fill=COL["skin"])


def draw_raise(d, x, foot_y, p, holding=True, pedestal_star=False):
    bob = 3.0 * math.sin(p * 2 * math.pi * 0.85) * smooth(.55, .7, p)
    torso, hip, sh, head = body_base(d, x, foot_y, bob=bob, lean=-2)
    hx, hy = head
    # legs, slightly wider proud stance
    limb(d, [(hip[0] - 16, hip[1]), (x - 29, foot_y - 63), (x - 35, foot_y - 13)], COL["leg_dark"], 25)
    limb(d, [(hip[0] + 16, hip[1]), (x + 29, foot_y - 63), (x + 35, foot_y - 13)], COL["leg"], 25)
    d.rounded_rectangle((int(x - 53), int(foot_y - 15), int(x - 10), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    d.rounded_rectangle((int(x + 10), int(foot_y - 15), int(x + 54), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    # left arm relaxed
    limb(d, [(sh[0] - 33, sh[1] + 11), (x - 54, hip[1] - 37), (x - 49, hip[1] + 2)], COL["jacket_dark"], 21)
    d.ellipse((x - 61, hip[1] - 10, x - 37, hip[1] + 14), fill=COL["skin"])
    # right arm travels from pedestal (x+105, foot-48) to overhead.
    r = smooth(0.05, 0.58, p)
    down_hand = (x + 40, foot_y - 49)
    raised_hand = (x + 49, foot_y - 322 + bob)
    hand_x, hand_y = lerp(down_hand[0], raised_hand[0], r), lerp(down_hand[1], raised_hand[1], r)
    # elbow arcs outward while lifting, then up
    elbow_x = lerp(x + 79, x + 82, r)
    elbow_y = lerp(foot_y - 138, foot_y - 249 + bob, r) + math.sin(r * math.pi) * 24
    limb(d, [(sh[0] + 32, sh[1] + 11), (elbow_x, elbow_y), (hand_x, hand_y)], COL["jacket"], 22)
    d.ellipse((hand_x - 13, hand_y - 13, hand_x + 13, hand_y + 13), fill=COL["skin"])
    draw_torso(d, torso)
    d.line((sh[0], sh[1] - 3, hx, hy + 24), fill=COL["skin"], width=16)
    draw_head(d, hx, hy, look=4 if r > .3 else 6, tilt=-3 if r > .45 else 0)
    if r > 0.22:
        star_x = hand_x + lerp(0, -3, r)
        star_y = hand_y - 33 * smooth(.22, 1, r) + bob
        draw_star(d, star_x, star_y, .96 + 0.035 * math.sin(p * 2 * math.pi * 2.5), glow=r)
    elif pedestal_star:
        draw_star(d, x + 40, foot_y - 77, .82)
        # pedestal glow
    return hand_x, hand_y


def draw_run(d, x, foot_y, phase, moving_right=True):
    bob = 5.0 * abs(math.sin(phase))
    torso, hip, sh, head = body_base(d, x, foot_y, bob=bob, lean=12)
    direction = 1
    stride = math.sin(phase)
    # legs in a more folded running cycle
    for side, sw in ((-1, stride), (1, -stride)):
        lift = max(0.0, sw) * 62
        kx = x + side * 12 + sw * 30 + 11
        ky = foot_y - 66 - lift * .44
        fx = x + side * 8 + sw * 46 + 14
        fy = foot_y - 15 - lift
        limb(d, [(hip[0] + side * 14, hip[1]), (kx, ky), (fx, fy)], COL["leg"] if side > 0 else COL["leg_dark"], 25)
        d.rounded_rectangle((int(fx - 21), int(fy - 2), int(fx + 22), int(fy + 15)), radius=8, fill=COL["shoe"])
    arm = -stride
    # back arm
    ex, ey = x - 12 + arm * 44, hip[1] - 36 - abs(arm) * 12
    hx2, hy2 = x - 5 + arm * 52, hip[1] - 76 - arm * 8
    limb(d, [(sh[0] - 30, sh[1] + 11), (ex, ey), (hx2, hy2)], COL["jacket_dark"], 21)
    d.ellipse((hx2 - 11, hy2 - 11, hx2 + 11, hy2 + 11), fill=COL["skin"])
    draw_torso(d, torso)
    d.line((sh[0], sh[1] - 3, head[0], head[1] + 24), fill=COL["skin"], width=16)
    draw_head(d, head[0], head[1], look=6, tilt=2)
    # front arm bent
    ex2, ey2 = x + 35 - arm * 38, hip[1] - 51 - abs(arm) * 10
    hx3, hy3 = x + 51 - arm * 24, hip[1] - 89 - arm * 12
    limb(d, [(sh[0] + 31, sh[1] + 11), (ex2, ey2), (hx3, hy3)], COL["jacket"], 21)
    d.ellipse((hx3 - 11, hy3 - 11, hx3 + 11, hy3 + 11), fill=COL["skin"])
    # speed lines trailing
    for j in range(3):
        yy = foot_y - 185 + j * 40
        xx = x - 80 - j * 7 - (phase * 20 % 17)
        d.line((xx - 32, yy, xx, yy), fill=(55, 139, 159), width=3)


def draw_jump(d, x, foot_y, p):
    # 0–0.13 load, 0.13–0.80 airborne, rest landing.
    torso = hip = sh = head = None
    if p < 0.13:
        q = p / 0.13
        drop = 28 * math.sin(q * math.pi / 2)
        torso, hip, sh, head = body_base(d, x, foot_y, bob=drop, lean=0)
        # crouched legs
        limb(d, [(hip[0] - 15, hip[1]), (x - 41, foot_y - 63), (x - 28, foot_y - 13)], COL["leg_dark"], 25)
        limb(d, [(hip[0] + 15, hip[1]), (x + 41, foot_y - 63), (x + 28, foot_y - 13)], COL["leg"], 25)
        d.rounded_rectangle((int(x - 48), int(foot_y - 15), int(x - 8), int(foot_y + 3)), radius=8, fill=COL["shoe"])
        d.rounded_rectangle((int(x + 8), int(foot_y - 15), int(x + 49), int(foot_y + 3)), radius=8, fill=COL["shoe"])
        limb(d, [(sh[0] - 32, sh[1] + 11), (x - 64, hip[1] - 12), (x - 68, hip[1] + 23)], COL["jacket_dark"], 21)
        limb(d, [(sh[0] + 32, sh[1] + 11), (x + 64, hip[1] - 12), (x + 68, hip[1] + 23)], COL["jacket"], 21)
        for sign in (-1, 1):
            d.ellipse((x + sign * 68 - 11, hip[1] + 13, x + sign * 68 + 11, hip[1] + 35), fill=COL["skin"])
        draw_torso(d, torso)
        d.line((sh[0], sh[1] - 3, head[0], head[1] + 24), fill=COL["skin"], width=16)
        draw_head(d, head[0], head[1])
        return False, None
    if p < 0.80:
        q = (p - .13) / .67
        h = 155 * math.sin(q * math.pi)
        air_y = foot_y - h
        bob = 0
        torso, hip, sh, head = body_base(d, x, air_y, bob=0, lean=0)
        # knees tucked toward chest
        tuck = math.sin(q * math.pi)
        limb(d, [(hip[0] - 15, hip[1]), (x - 45, hip[1] + 37 - 8 * tuck), (x - 28, foot_y - 58 - h * .20)],
             COL["leg_dark"], 25)
        limb(d, [(hip[0] + 15, hip[1]), (x + 46, hip[1] + 34 - 8 * tuck), (x + 31, foot_y - 60 - h * .16)],
             COL["leg"], 25)
        d.rounded_rectangle((int(x - 45), int(foot_y - 59 - h * .20), int(x - 5), int(foot_y - 42 - h * .20)), radius=8, fill=COL["shoe"])
        d.rounded_rectangle((int(x + 7), int(foot_y - 61 - h * .16), int(x + 48), int(foot_y - 44 - h * .16)), radius=8, fill=COL["shoe"])
        # arms overhead reaching for star
        reach = smooth(.08, .36, q)
        sign_l, sign_r = -1, 1
        for sign in (sign_l, sign_r):
            sx = sh[0] + sign * 32
            ex = x + sign * lerp(50, 47, reach)
            ey = lerp(hip[1] - 40, sh[1] - 45, reach)
            hx = x + sign * lerp(46, 24, reach)
            hy = lerp(hip[1] + 2, sh[1] - 89, reach)
            limb(d, [(sx, sh[1] + 11), (ex, ey), (hx, hy)], COL["jacket"] if sign > 0 else COL["jacket_dark"], 21)
            d.ellipse((hx - 12, hy - 12, hx + 12, hy + 12), fill=COL["skin"])
        draw_torso(d, torso)
        d.line((sh[0], sh[1] - 3, head[0], head[1] + 24), fill=COL["skin"], width=16)
        draw_head(d, head[0], head[1], look=0, tilt=-3)
        # star falls into both hands around apex, then is held in right hand
        catch = smooth(.28, .5, q)
        star_start_x, star_start_y = x + 38, foot_y - 408
        target_x, target_y = x + 22, sh[1] - 120
        sx = lerp(star_start_x, target_x, catch)
        sy = lerp(star_start_y, target_y, catch)
        if q > .5:
            sx = x + 22 + 4 * math.sin((q - .5) * 10)
            sy = target_y - 3 * math.sin((q - .5) * 8)
        draw_star(d, sx, sy, 1.0 + .05 * math.sin(q * 20))
        return True, (sx, sy)
    # landing and absorbing the landing with a soft bend
    q = (p - .80) / .20
    drop = 20 * math.sin(q * math.pi)
    torso, hip, sh, head = body_base(d, x, foot_y, bob=drop, lean=0)
    limb(d, [(hip[0] - 15, hip[1]), (x - 33, foot_y - 62), (x - 28, foot_y - 13)], COL["leg_dark"], 25)
    limb(d, [(hip[0] + 15, hip[1]), (x + 33, foot_y - 62), (x + 28, foot_y - 13)], COL["leg"], 25)
    d.rounded_rectangle((int(x - 48), int(foot_y - 15), int(x - 8), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    d.rounded_rectangle((int(x + 8), int(foot_y - 15), int(x + 49), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    limb(d, [(sh[0] - 32, sh[1] + 11), (x - 55, hip[1] - 29), (x - 48, hip[1] + 8)], COL["jacket_dark"], 21)
    d.ellipse((x - 61, hip[1] - 3, x - 37, hip[1] + 21), fill=COL["skin"])
    draw_torso(d, torso)
    d.line((sh[0], sh[1] - 3, head[0], head[1] + 24), fill=COL["skin"], width=16)
    draw_head(d, head[0], head[1])
    limb(d, [(sh[0] + 32, sh[1] + 11), (x + 58, hip[1] - 22), (x + 55, hip[1] + 10)], COL["jacket"], 21)
    d.ellipse((x + 43, hip[1] - 2, x + 68, hip[1] + 23), fill=COL["skin"])
    draw_star(d, x + 55, hip[1] + 25, .78)
    return False, None


def draw_crouch_cycle(d, x, foot_y, t):
    cycle = 2.75
    q = (t % cycle) / cycle
    c = (1 - math.cos(q * 2 * math.pi)) / 2
    c = min(1, max(0, c))
    drop = 76 * c
    bob = drop
    torso, hip, sh, head = body_base(d, x, foot_y, bob=bob, lean=7 * c)
    # legs bent outward with knees splayed
    limb(d, [(hip[0] - 15, hip[1]), (x - 22 - 21 * c, foot_y - 63 + 19 * c), (x - 28, foot_y - 13)], COL["leg_dark"], 25)
    limb(d, [(hip[0] + 15, hip[1]), (x + 22 + 21 * c, foot_y - 63 + 19 * c), (x + 28, foot_y - 13)], COL["leg"], 25)
    d.rounded_rectangle((int(x - 48), int(foot_y - 15), int(x - 8), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    d.rounded_rectangle((int(x + 8), int(foot_y - 15), int(x + 49), int(foot_y + 3)), radius=8, fill=COL["shoe"])
    # both hands reach toward shoe as c grows
    for sign, color in ((-1, COL["jacket_dark"]), (1, COL["jacket"])):
        sx, sy = sh[0] + sign * 32, sh[1] + 11
        ex, ey = x + sign * lerp(51, 35, c), lerp(hip[1] - 37, foot_y - 72, c)
        hx, hy = x + sign * lerp(46, 24, c), lerp(hip[1] + 2, foot_y - 29, c)
        limb(d, [(sx, sy), (ex, ey), (hx, hy)], color, 21)
        d.ellipse((hx - 12, hy - 12, hx + 12, hy + 12), fill=COL["skin"])
    draw_torso(d, torso)
    d.line((sh[0], sh[1] - 3, head[0], head[1] + 24), fill=COL["skin"], width=16)
    draw_head(d, head[0], head[1], look=8 * c)
    # two tick marks showing retry count
    for i in range(2):
        bx = x - 116 + i * 27
        by = foot_y - 195
        active = q > (i + .05) * .5
        d.rounded_rectangle((bx, by, bx + 17, by + 17), radius=5, fill=COL["rose"] if active and c > .42 else (67, 48, 66))
    # star is parked on a little plinth
    d.rounded_rectangle((x + 15, foot_y - 46, x + 65, foot_y - 34), radius=5, fill=(34, 65, 88))
    draw_star(d, x + 40, foot_y - 76, .82)


def event_at(t):
    for e in EVENTS:
        if e["start"] <= t < e["end"]:
            return e
    return EVENTS[-1]


def draw_hud(image, t, event, *, minimal=False):
    d = ImageDraw.Draw(image)
    role_color = {"important": COL["amber"], "ordinary": COL["cyan"], "redundant": COL["rose"]}[event["role"]]
    if not minimal:
        # Everything in the HUD lives inside the central 405px "vertical safe
        # column" so a 9:16 centre crop remains legible without a blur pad.
        brand_text = "ACTIONCUT · 合成演示"
        d.rounded_rectangle((456, 29, 654, 61), radius=16, fill=(11, 36, 53), outline=(42, 143, 163), width=1)
        d.ellipse((466, 41, 474, 49), fill=COL["cyan"])
        d.text((483, 35), brand_text, font=F_SMALL, fill=(118, 227, 238))
        # accent bar + title
        d.rounded_rectangle((448, 88, 454, 136), radius=3, fill=role_color)
        head_text = f"{event['id']}  ·  {event['hud']}"
        d.text((464, 86), head_text, font=F_LABEL, fill=COL["text"])
        role_text = {"important": "重要动作", "ordinary": "普通动作", "redundant": "冗余动作"}[event["role"]]
        d.rounded_rectangle((467, 148, 567, 179), radius=15, fill=(9, 25, 42), outline=role_color, width=1)
        d.text((480, 152), role_text, font=_font(17, True), fill=role_color)
        d.text((468, 188), event["sub"], font=_font(20), fill=COL["muted"])
        # timecode
        tc = f"00:{int(t)//60:02d}:{int(t)%60:02d}.{int((t-int(t))*1000):03d}"
        time_font = _font(17, True)
        tb = d.textbbox((0, 0), tc, font=time_font)
        d.rounded_rectangle((834 - (tb[2] - tb[0]) - 16, 35, 834, 69), radius=11, fill=(9, 25, 42))
        d.text((834 - (tb[2] - tb[0]) - 8, 42), tc, font=time_font, fill=(198, 216, 232))
    # progress strip
    x0, x1, y = 458, 834, 690
    d.line((x0, y, x1, y), fill=(48, 67, 92), width=4)
    d.line((x0, y, x0 + (x1 - x0) * t / DUR, y), fill=COL["cyan"], width=4)
    for e in EVENTS:
        ex = x0 + (x1 - x0) * e["start"] / DUR
        c = {"important": COL["amber"], "ordinary": COL["cyan"], "redundant": COL["rose"]}[e["role"]]
        d.ellipse((ex - 3, y - 3, ex + 3, y + 3), fill=c)
        if e["id"] == event["id"]:
            endx = x0 + (x1 - x0) * e["end"] / DUR
            d.line((ex, y, endx, y), fill=c, width=4)
    foot_font = _font(13)
    d.text((450, 667), "合成演示素材 · 非实拍", font=foot_font, fill=(120, 148, 174))
    right_text = "MOTION STUDY / 36s"
    rb = d.textbbox((0, 0), right_text, font=foot_font)
    d.text((836 - (rb[2] - rb[0]), 667), right_text, font=foot_font, fill=(120, 148, 174))


def draw_frame(t):
    image = BG.copy()
    d = ImageDraw.Draw(image)
    event = event_at(t)
    eid = event["id"]
    if eid == "E001":
        # empty stage with a soft scanning light halo
        pulse = .5 + .5 * math.sin(t * math.pi)
        r = int(125 + 20 * pulse)
        d.ellipse((640 - r, 546 - r * .27, 640 + r, 546 + r * .27), outline=(37, 112, 134), width=2)
        for i in range(3):
            bx = 265 + i * 45
            d.rounded_rectangle((bx, 501, bx + 28, 506), radius=2, fill=(35, 79, 100))
    elif eid == "E002":
        p = (t - 4.0) / 3.0
        x = lerp(525, 585, smooth(0, 1, p))
        draw_walk(d, x, FLOOR + 22, t * 2 * math.pi * 1.7, moving_right=True)
    elif eid == "E003":
        p = (t - 7.0) / 3.5
        draw_raise(d, 580, FLOOR + 22, p, pedestal_star=False)
        # soft rays behind star (subtle enough for antialias)
    elif eid == "E004":
        t2 = t - 10.5
        look = 7 * math.sin(t2 * 1.5)
        draw_stand(d, 580, FLOOR + 22, t2, arms="down", head_look=look, bob_amp=2.0)
        # twinkling thought dots
        for i in range(3):
            a = .35 + .35 * math.sin(t2 * 3 - i * .9)
            rr = int(4 + 2 * a)
            d.ellipse((633 + i * 13, 286 - i * 4 - rr, 633 + i * 13 + rr * 2, 286 - i * 4 + rr), fill=(92, 141, 167))
    elif eid == "E005":
        p = (t - 15.5) / 4.0
        x = lerp(580, 745, p)
        draw_run(d, x, FLOOR + 22, (t - 15.5) * 2 * math.pi * 3.25)
    elif eid == "E006":
        p = (t - 19.5) / 3.0
        x = lerp(745, 755, p)
        draw_jump(d, x, FLOOR + 22, p)
    elif eid == "E007":
        draw_crouch_cycle(d, 745, FLOOR + 22, t - 22.5)
    elif eid == "E008":
        p = (t - 28.0) / 4.0
        draw_raise(d, 745, FLOOR + 22, p, pedestal_star=True)
    elif eid == "E009":
        p = (t - 32.0) / 4.0
        x = lerp(745, 525, p)
        draw_walk(d, x, FLOOR + 22, (t - 32.0) * 2 * math.pi * 1.45, moving_right=False, carry=False)
        # star is carried in the hand on the stage-side of the body
        hip_y = FLOOR + 22 - 124
        draw_star(d, x - 45, hip_y + 10, .55)
    # Keep the airborne hero action clean: the top lower-third slides away
    # while the character is off the ground, leaving only the progress strip.
    minimal = eid == "E006" and 0.13 <= ((t - 19.5) / 3.0) < 0.80
    draw_hud(image, t, event, minimal=minimal)
    return image


def make_audio(path: Path):
    sr = 48000
    n = int(DUR * sr)
    t = np.arange(n, dtype=np.float32) / sr
    audio = np.zeros(n, dtype=np.float32)
    # soft ambient pad
    for freq, amp, phase in ((110, .055, 0), (164.81, .035, .7), (220, .025, 1.3)):
        audio += amp * np.sin(2 * np.pi * freq * t + phase) * (0.72 + .28 * np.sin(2 * np.pi * .17 * t))

    def add_tone(start, dur, freq, amp, decay=1.0):
        i0 = int(start * sr)
        i1 = min(n, int((start + dur) * sr))
        if i1 <= i0:
            return
        tt = np.arange(i1 - i0, dtype=np.float32) / sr
        env = np.exp(-tt * decay) * np.minimum(1.0, tt / .012)
        audio[i0:i1] += amp * np.sin(2 * np.pi * freq * tt) * env

    def add_noise(start, dur, amp, decay=3.5, seed=4):
        rng = np.random.default_rng(seed + int(start * 10))
        i0 = int(start * sr)
        i1 = min(n, int((start + dur) * sr))
        tt = np.arange(i1 - i0, dtype=np.float32) / sr
        env = np.exp(-tt * decay) * np.minimum(1.0, tt / .01)
        audio[i0:i1] += amp * rng.normal(0, 1, i1 - i0).astype(np.float32) * env

    # walking taps
    for tt in np.arange(4.08, 7.0, .29):
        add_tone(float(tt), .12, 145, .12, decay=28)
    # star-raise sparkle
    for tt, freq in ((7.35, 523.25), (7.64, 659.25), (7.98, 783.99), (8.38, 1046.5)):
        add_tone(tt, .75, freq, .11, decay=5)
    # wait: clock ticks, kept soft
    for i, tt in enumerate(np.arange(11.0, 15.45, .65)):
        add_tone(float(tt), .09, 760 if i % 2 else 680, .036, decay=45)
    # run: faster steps + rising tone
    for i, tt in enumerate(np.arange(15.56, 19.44, .27)):
        add_tone(float(tt), .1, 112 + (i % 2) * 20, .13, decay=28)
    add_noise(15.5, .6, .045, decay=4, seed=2)
    # jump: whoosh, grab chime, landing thud
    add_noise(19.72, 1.1, .09, decay=2.2, seed=7)
    for tt, freq in ((20.42, 659.25), (20.5, 987.77), (20.59, 1318.5)):
        add_tone(tt, 1.1, freq, .12, decay=4.5)
    add_tone(22.28, .22, 82, .17, decay=20)
    # crouch cloth rustles x2
    for tt in (23.0, 25.75):
        add_noise(tt, .42, .042, decay=7, seed=int(tt * 10))
    # final raise sparkle
    for tt, freq in ((28.2, 523.25), (28.34, 659.25), (28.48, 783.99), (28.62, 1046.5), (28.8, 1318.5)):
        add_tone(tt, .85, freq, .105, decay=4.8)
    # exit steps
    for tt in np.arange(32.15, 35.85, .31):
        add_tone(float(tt), .12, 138, .105, decay=27)
    peak = float(np.max(np.abs(audio)))
    if peak > 0:
        audio *= .72 / peak
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sr)
        wav.writeframes(pcm.tobytes())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    wav = out.with_suffix(".wav")
    make_audio(wav)
    cmd = [
        args.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-f", "rawvideo", "-vcodec", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        "-i", str(wav), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
        "-r", str(FPS), "-c:a", "aac", "-b:a", "160k", "-t", str(DUR), "-movflags", "+faststart", str(out),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    try:
        for i in range(int(DUR * FPS)):
            image = draw_frame(i / FPS)
            proc.stdin.write(image.tobytes())
            if i % 150 == 0:
                print(f"rendering {i}/{int(DUR * FPS)}", flush=True)
        proc.stdin.close()
        code = proc.wait()
        if code != 0:
            raise SystemExit(code)
    finally:
        if proc.poll() is None:
            proc.kill()
        wav.unlink(missing_ok=True)
    print(out, out.stat().st_size)


if __name__ == "__main__":
    main()
