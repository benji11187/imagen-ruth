import os, sys
if sys.platform.startswith("linux") and "LIBGL_ALWAYS_SOFTWARE" not in os.environ:
    os.environ["LIBGL_ALWAYS_SOFTWARE"] = "1"

import math
import random, threading, time
import pyray as pr
from raylib import rl

FRAG_SHADER_SRC = """
#version 330
in vec2 fragTexCoord;
in vec4 fragColor;
uniform sampler2D texture0;
uniform float baseDepthY;
uniform float minScreenY;
uniform float maxScreenY;
uniform float depthBias;
out vec4 finalColor;
void main() {
    vec4 texel = texture(texture0, fragTexCoord) * fragColor;
    if (texel.a < 0.1) discard;
    float normY = clamp((baseDepthY - minScreenY) / (maxScreenY - minScreenY), 0.0, 1.0);
    gl_FragDepth = clamp(1.0 - normY + depthBias, 0.0, 0.999);
    finalColor = texel;
}
"""

SCREEN_W = 1280
SCREEN_H = 720
TILE_W = 64
TILE_H = 32
GRID_SIZE = 28
BASE_ORIGIN_X = 680
BASE_ORIGIN_Y = 120

GRAVITY = 9.81
MAX_TILT = 0.85
SEA_LEVEL_DRAG = 0.045
SCALE_HEIGHT = 45.0

REENTRY_ARM_ALTITUDE = 45.0
SAFE_LANDING_SPEED = 4.6
SAFE_LANDING_TILT = 0.24
PAD_GX = 14.5
PAD_GY = 14.5
PAD_RADIUS = 1.05

ROCKET_SPECS = {
    "shuttle_heavy": {
        "name": "Orbital Shuttle Heavy",
        "mass": 1450.0,
        "max_thrust": 36500.0,
        "torque": 4.4,
        "damping": 3.0,
    },
    "quad_lander": {
        "name": "Quad-Leg Heavy Lander",
        "mass": 1200.0,
        "max_thrust": 30000.0,
        "torque": 5.2,
        "damping": 3.4,
    },
}


def grid_to_screen(gx, gy, z, cam_offset_y):
    sx = BASE_ORIGIN_X + (gx - gy) * (TILE_W * 0.5)
    sy = BASE_ORIGIN_Y + (gx + gy) * (TILE_H * 0.5) - (z * TILE_H) + cam_offset_y
    return sx, sy


def _rgba(c):
    if isinstance(c, tuple):
        return c[0], c[1], c[2], c[3] if len(c) > 3 else 255
    return c.r, c.g, c.b, c.a


def lerp_color(c1, c2, t):
    t = max(0.0, min(1.0, t))
    r1, g1, b1, _ = _rgba(c1)
    r2, g2, b2, _ = _rgba(c2)
    return pr.Color(
        int(r1 + (r2 - r1) * t),
        int(g1 + (g2 - g1) * t),
        int(b1 + (b2 - b1) * t),
        255,
    )


class ProceduralAudioEngine:
    SAMPLE_RATE = 22050
    CHUNK_SIZE = 2048

    def __init__(self):
        self.enabled = False
        try:
            pr.init_audio_device()
            if pr.is_audio_device_ready():
                pr.set_master_volume(1.0)
                pr.set_audio_stream_buffer_size_default(self.CHUNK_SIZE)
                self.stream = pr.load_audio_stream(self.SAMPLE_RATE, 16, 2)
                self.buf = pr.ffi.new(f"short[{self.CHUNK_SIZE * 2}]")
                pr.update_audio_stream(self.stream, self.buf, self.CHUNK_SIZE)
                pr.play_audio_stream(self.stream)
                self.enabled = True
        except Exception:
            self.enabled = False

        self.lp_engine = 0.0
        self.lp_plasma_low = 0.0
        self.lp_plasma_mid = 0.0
        self.sub_phase = 0.0
        self.beep_phase = 0.0
        self.beep_timer = 0.0
        self.rcs_timer = 0.0
        self.event_timer = 0.0
        self.event_kind = ""
        self.lp_event = 0.0
        self.noise_lut = [random.uniform(-1.0, 1.0) for _ in range(65536)]
        self.noise_idx = 0
        self.params = (0.0, 0.0, False, 0.0, False, 'quad_lander', 1.0, 0.0)
        self._running = True
        if self.enabled:
            threading.Thread(target=self._audio_worker, daemon=True).start()

    def trigger_rcs(self):
        self.rcs_timer = 0.09

    def trigger_event(self, kind):
        self.event_kind = kind
        self.event_timer = 0.35 if kind == "land" else 1.15

    def update(self, throttle, reentry_heat, auto_active, crash_risk, muted, rocket_type='quad_lander', air_density=1.0, pan=0.0):
        self.params = (throttle, reentry_heat, auto_active, crash_risk, muted, rocket_type, air_density, pan)

    def _audio_worker(self):
        dt_chunk = self.CHUNK_SIZE / float(self.SAMPLE_RATE)
        while self._running:
          throttle, reentry_heat, auto_active, crash_risk, muted, rocket_type, air_density, pan = self.params
          if pr.is_audio_stream_processed(self.stream):
              if muted:
                  for i in range(self.CHUNK_SIZE * 2): self.buf[i] = 0
                  pr.update_audio_stream(self.stream, self.buf, self.CHUNK_SIZE)
                  continue
              self.beep_timer += dt_chunk
              self.rcs_timer = max(0.0, self.rcs_timer - dt_chunk)
              self.event_timer = max(0.0, self.event_timer - dt_chunk)
              beep_on = (self.beep_timer % 0.28 < 0.09 or 0.13 <= self.beep_timer % 0.28 < 0.21) if auto_active else (crash_risk >= 0.5 and (self.beep_timer % max(0.22, 0.65 - crash_risk * 0.45)) < 0.08)
              sub_inc = (2.0 * math.pi * (42.0 + throttle * 24.0)) / self.SAMPLE_RATE
              beep_inc = (2.0 * math.pi * (1040.0 if auto_active else 740.0)) / self.SAMPLE_RATE
              rcs_amp = 0.14 if self.rcs_timer > 0.0 else 0.0
              atmo_hf = 0.18 + 0.82 * max(0.0, min(1.0, air_density))
              pan_c = max(-0.85, min(0.85, pan))
              gain_l = math.sqrt(0.5 * (1.0 - pan_c)) * 1.35
              gain_r = math.sqrt(0.5 * (1.0 + pan_c)) * 1.35
              for i in range(self.CHUNK_SIZE):
                  self.noise_idx = (self.noise_idx + 1) & 65535
                  w = self.noise_lut[self.noise_idx]
                  if rocket_type == "quad_lander":
                      self.lp_engine += 0.065 * (w - self.lp_engine)
                      self.sub_phase = (self.sub_phase + sub_inc * 1.15) % math.tau
                      eng = (self.lp_engine * 2.1 + math.sin(self.sub_phase) * 0.42 + (w * 0.22 * atmo_hf if random.random() < 0.12 * throttle else 0.0)) * (throttle ** 0.8) * 0.65
                  else:
                      self.lp_engine += 0.032 * (w - self.lp_engine)
                      self.sub_phase = (self.sub_phase + sub_inc * 0.82) % math.tau
                      eng = (self.lp_engine * 2.8 + math.sin(self.sub_phase) * 0.48 + (w - self.lp_engine) * 0.34 * atmo_hf) * (throttle ** 0.85) * 0.72
                  self.lp_plasma_low += 0.025 * (w - self.lp_plasma_low)
                  self.lp_plasma_mid += 0.18 * (w - self.lp_plasma_mid)
                  pl = ((self.lp_plasma_mid - self.lp_plasma_low) * 2.4 * atmo_hf + self.lp_plasma_low * 1.2) * (reentry_heat ** 1.1) * 0.75
                  self.beep_phase = (self.beep_phase + beep_inc) % math.tau
                  bp = math.sin(self.beep_phase) * 0.20 if beep_on else 0.0
                  rcs = (w - self.lp_plasma_mid) * rcs_amp * atmo_hf
                  ev = 0.0
                  if self.event_timer > 0.0:
                      self.lp_event += 0.025 * (w - self.lp_event)
                      ev = self.lp_event * (3.0 * (self.event_timer / 0.35) if self.event_kind == "land" else 4.5 * ((self.event_timer / 1.15) ** 1.4))
                  wm = eng + pl + rcs + ev
                  self.buf[i * 2] = int(math.tanh(wm * gain_l + bp) * 32000)
                  self.buf[i * 2 + 1] = int(math.tanh(wm * gain_r + bp) * 32000)
              pr.update_audio_stream(self.stream, self.buf, self.CHUNK_SIZE)
          else:
              time.sleep(0.008)

    def close(self):
        self._running = False
        time.sleep(0.03)
        if self.enabled:
            pr.stop_audio_stream(self.stream)
            pr.unload_audio_stream(self.stream)
            pr.close_audio_device()


def make_tile_texture(is_pad=False):
    img = pr.gen_image_color(TILE_W, TILE_H, pr.BLANK)
    cx, cy = TILE_W // 2, TILE_H // 2
    top = pr.Vector2(cx, 0)
    right = pr.Vector2(TILE_W, cy)
    bottom = pr.Vector2(cx, TILE_H)
    left = pr.Vector2(0, cy)

    if is_pad:
        c_left = pr.Color(68, 74, 88, 255)
        c_right = pr.Color(55, 60, 72, 255)
        c_line = pr.Color(240, 190, 45, 255)
    else:
        c_left = pr.Color(72, 134, 66, 255)
        c_right = pr.Color(64, 122, 58, 255)
        c_line = pr.Color(48, 94, 44, 255)

    pr.image_draw_triangle(img, top, left, bottom, c_left)
    pr.image_draw_triangle(img, top, bottom, right, c_right)
    pr.image_draw_line_v(img, top, right, c_line)
    pr.image_draw_line_v(img, right, bottom, c_line)
    pr.image_draw_line_v(img, bottom, left, c_line)
    pr.image_draw_line_v(img, left, top, c_line)

    if is_pad:
        pr.image_draw_circle_lines(img, cx, cy, 12, pr.Color(245, 195, 50, 255))
        pr.image_draw_circle_lines(img, cx, cy, 6, pr.Color(245, 195, 50, 255))

    tex = pr.load_texture_from_image(img)
    pr.unload_image(img)
    return tex


def make_building_texture(wall_height):
    w, h = TILE_W, TILE_H + wall_height
    img = pr.gen_image_color(w, h, pr.BLANK)
    cx = w // 2
    half_h = TILE_H // 2

    r_top = pr.Vector2(cx, 0)
    r_right = pr.Vector2(w, half_h)
    r_bottom = pr.Vector2(cx, TILE_H)
    r_left = pr.Vector2(0, half_h)

    b_right = pr.Vector2(w, half_h + wall_height)
    b_bottom = pr.Vector2(cx, TILE_H + wall_height)
    b_left = pr.Vector2(0, half_h + wall_height)

    pr.image_draw_triangle(img, r_left, b_left, b_bottom, pr.Color(140, 102, 86, 255))
    pr.image_draw_triangle(img, r_left, b_bottom, r_bottom, pr.Color(140, 102, 86, 255))
    pr.image_draw_triangle(img, r_bottom, b_bottom, b_right, pr.Color(105, 75, 62, 255))
    pr.image_draw_triangle(img, r_bottom, b_right, r_right, pr.Color(105, 75, 62, 255))
    pr.image_draw_triangle(img, r_top, r_left, r_bottom, pr.Color(185, 142, 118, 255))
    pr.image_draw_triangle(img, r_top, r_bottom, r_right, pr.Color(185, 142, 118, 255))
    pr.image_draw_line_v(img, r_top, r_right, pr.Color(235, 195, 75, 255))
    pr.image_draw_line_v(img, r_top, r_left, pr.Color(235, 195, 75, 255))
    pr.image_draw_circle_lines(img, cx, half_h, 9, pr.Color(245, 200, 65, 255))

    tex = pr.load_texture_from_image(img)
    pr.unload_image(img)
    return tex


def make_shuttle_heavy_texture(legs_deployed):
    w, h = 68, 96
    img = pr.gen_image_color(w, h, pr.BLANK)
    cx = w // 2

    for side in (-1, 1):
        bx = cx + side * 13
        pr.image_draw_triangle(img, pr.Vector2(bx, 48), pr.Vector2(bx - 4, 60), pr.Vector2(bx + 4, 60), pr.Color(195, 200, 208, 255))
        pr.image_draw_rectangle(img, bx - 4, 60, 8, 30, pr.Color(175, 182, 192, 255))
        pr.image_draw_rectangle(img, bx, 60, 4, 30, pr.Color(135, 142, 152, 255))
        pr.image_draw_rectangle(img, bx - 4, 86, 8, 4, pr.Color(45, 50, 58, 255))
        pr.image_draw_triangle(img, pr.Vector2(bx - 3, 90), pr.Vector2(bx - 5, 95), pr.Vector2(bx + 5, 95), pr.Color(35, 38, 45, 255))

    pr.image_draw_line_ex(img, pr.Vector2(cx, 2), pr.Vector2(cx, 11), 2, pr.LIGHTGRAY)
    pr.image_draw_triangle(img, pr.Vector2(cx, 10), pr.Vector2(cx - 7, 26), pr.Vector2(cx + 7, 26), pr.Color(215, 220, 228, 255))
    pr.image_draw_rectangle(img, cx - 7, 26, 14, 15, pr.Color(205, 210, 218, 255))
    pr.image_draw_rectangle(img, cx, 26, 7, 15, pr.Color(165, 172, 182, 255))
    pr.image_draw_rectangle(img, cx - 8, 41, 16, 4, pr.Color(42, 46, 54, 255))
    pr.image_draw_rectangle(img, cx - 8, 45, 16, 45, pr.Color(195, 202, 212, 255))
    pr.image_draw_rectangle(img, cx, 45, 8, 45, pr.Color(152, 160, 172, 255))
    pr.image_draw_rectangle(img, cx - 8, 86, 16, 4, pr.Color(45, 50, 58, 255))
    pr.image_draw_triangle(img, pr.Vector2(cx - 5, 90), pr.Vector2(cx - 7, 95), pr.Vector2(cx + 7, 95), pr.Color(35, 38, 45, 255))

    pr.image_draw_triangle(img, pr.Vector2(cx, 54), pr.Vector2(cx - 5, 64), pr.Vector2(cx + 5, 64), pr.RAYWHITE)
    pr.image_draw_triangle(img, pr.Vector2(cx - 4, 68), pr.Vector2(cx - 14, 83), pr.Vector2(cx - 4, 83), pr.Color(235, 240, 248, 255))
    pr.image_draw_triangle(img, pr.Vector2(cx + 4, 68), pr.Vector2(cx + 4, 83), pr.Vector2(cx + 14, 83), pr.Color(215, 222, 232, 255))
    pr.image_draw_rectangle(img, cx - 4, 64, 8, 21, pr.RAYWHITE)
    pr.image_draw_line_ex(img, pr.Vector2(cx, 72), pr.Vector2(cx, 85), 2, pr.Color(55, 60, 70, 255))

    if legs_deployed:
        pr.image_draw_line_ex(img, pr.Vector2(cx - 15, 84), pr.Vector2(cx - 23, 95), 2, pr.Color(235, 185, 50, 255))
        pr.image_draw_line_ex(img, pr.Vector2(cx + 15, 84), pr.Vector2(cx + 23, 95), 2, pr.Color(235, 185, 50, 255))

    tex = pr.load_texture_from_image(img)
    pr.unload_image(img)
    return tex


def make_quad_lander_texture(legs_deployed):
    w, h = 72, 96
    img = pr.gen_image_color(w, h, pr.BLANK)
    cx = w // 2

    pr.image_draw_triangle(img, pr.Vector2(cx - 9, 26), pr.Vector2(cx - 15, 36), pr.Vector2(cx - 9, 46), pr.Color(42, 46, 52, 255))
    pr.image_draw_triangle(img, pr.Vector2(cx + 9, 24), pr.Vector2(cx + 9, 47), pr.Vector2(cx + 16, 37), pr.Color(35, 38, 44, 255))

    pr.image_draw_triangle(img, pr.Vector2(cx - 4, 6), pr.Vector2(cx - 7, 13), pr.Vector2(cx + 7, 13), pr.Color(48, 52, 58, 255))
    pr.image_draw_triangle(img, pr.Vector2(cx - 4, 6), pr.Vector2(cx + 7, 13), pr.Vector2(cx + 4, 6), pr.Color(48, 52, 58, 255))

    pr.image_draw_triangle(img, pr.Vector2(cx - 7, 13), pr.Vector2(cx - 10, 38), pr.Vector2(cx + 10, 38), pr.Color(235, 238, 242, 255))
    pr.image_draw_triangle(img, pr.Vector2(cx - 7, 13), pr.Vector2(cx + 10, 38), pr.Vector2(cx + 7, 13), pr.Color(210, 215, 222, 255))

    pr.image_draw_rectangle(img, cx - 11, 38, 22, 44, pr.Color(225, 228, 234, 255))
    pr.image_draw_rectangle(img, cx + 1, 38, 10, 44, pr.Color(192, 198, 206, 255))
    pr.image_draw_rectangle(img, cx - 6, 42, 4, 36, pr.Color(45, 48, 54, 255))
    pr.image_draw_rectangle(img, cx + 2, 42, 4, 36, pr.Color(38, 42, 48, 255))

    pr.image_draw_rectangle(img, cx - 13, 76, 8, 2, pr.Color(210, 50, 45, 255))
    pr.image_draw_rectangle(img, cx + 5, 76, 8, 2, pr.Color(210, 50, 45, 255))

    for nx in (cx - 6, cx + 6):
        pr.image_draw_triangle(img, pr.Vector2(nx - 3, 82), pr.Vector2(nx - 5, 91), pr.Vector2(nx + 5, 91), pr.Color(48, 52, 58, 255))
        pr.image_draw_triangle(img, pr.Vector2(nx - 3, 82), pr.Vector2(nx + 5, 91), pr.Vector2(nx + 3, 82), pr.Color(75, 80, 88, 255))

    if legs_deployed:
        pr.image_draw_line_ex(img, pr.Vector2(cx - 10, 58), pr.Vector2(cx - 21, 90), 3, pr.Color(150, 155, 162, 255))
        pr.image_draw_line_ex(img, pr.Vector2(cx + 10, 58), pr.Vector2(cx + 21, 90), 3, pr.Color(135, 140, 148, 255))
        pr.image_draw_line_ex(img, pr.Vector2(cx - 11, 60), pr.Vector2(cx - 27, 95), 4, pr.Color(235, 238, 242, 255))
        pr.image_draw_line_ex(img, pr.Vector2(cx - 11, 74), pr.Vector2(cx - 22, 82), 2, pr.Color(55, 60, 68, 255))
        pr.image_draw_rectangle(img, cx - 30, 93, 7, 3, pr.Color(45, 48, 55, 255))

        pr.image_draw_line_ex(img, pr.Vector2(cx + 11, 60), pr.Vector2(cx + 27, 95), 4, pr.Color(215, 220, 228, 255))
        pr.image_draw_line_ex(img, pr.Vector2(cx + 11, 74), pr.Vector2(cx + 22, 82), 2, pr.Color(55, 60, 68, 255))
        pr.image_draw_rectangle(img, cx + 23, 93, 7, 3, pr.Color(45, 48, 55, 255))
    else:
        pr.image_draw_rectangle(img, cx - 15, 58, 4, 28, pr.Color(195, 200, 208, 255))
        pr.image_draw_rectangle(img, cx + 11, 58, 4, 28, pr.Color(175, 180, 188, 255))

    tex = pr.load_texture_from_image(img)
    pr.unload_image(img)
    return tex


class IsoParticle:
    def __init__(self, gx, gy, z, vgx, vgy, vz, life, size, kind="flame"):
        self.gx = gx
        self.gy = gy
        self.z = z
        self.vgx = vgx
        self.vgy = vgy
        self.vz = vz
        self.life = life
        self.max_life = life
        self.size = size
        self.kind = kind

    def update(self, dt):
        self.gx += self.vgx * dt
        self.gy += self.vgy * dt
        self.z += self.vz * dt

        if self.kind == "smoke":
            self.vgx *= 0.94
            self.vgy *= 0.94
            self.vz *= 0.94
            self.size += 14.0 * dt
        elif self.kind == "plasma":
            self.vgx *= 0.91
            self.vgy *= 0.91
            self.size = max(1.5, self.size - 14.0 * dt)
        else:
            self.size = max(1.2, self.size - 11.0 * dt)

        if self.z < 0.04:
            self.z = 0.04
            self.vz = abs(self.vz) * 0.22
            self.vgx += random.uniform(-3.2, 3.2)
            self.vgy += random.uniform(-3.2, 3.2)

        self.life -= dt
        return self.life > 0.0


class IsoRocket:
    def __init__(self, rocket_type="quad_lander"):
        self.rocket_type = rocket_type
        self.reset()

    def set_rocket_type(self, rocket_type):
        self.rocket_type = rocket_type
        self.reset()

    def reset(self):
        spec = ROCKET_SPECS[self.rocket_type]
        self.mass = spec["mass"]
        self.max_thrust = spec["max_thrust"]
        self.torque = spec["torque"]
        self.damping = spec["damping"]
        self.max_upward_accel = (self.max_thrust / self.mass) - GRAVITY

        self.gx = PAD_GX
        self.gy = PAD_GY
        self.z = 0.0
        self.vgx = 0.0
        self.vgy = 0.0
        self.vz = 0.0

        self.tilt_gx = 0.0
        self.tilt_gy = 0.0
        self.vtilt_gx = 0.0
        self.vtilt_gy = 0.0

        self.throttle = 0.0
        self.sas_enabled = True
        self.gear_deployed = True

        self.reached_reentry_altitude = False
        self.auto_land_enabled = True
        self.auto_override_active = False
        self.auto_steer_to_target = False
        self.target_gx = PAD_GX
        self.target_gy = PAD_GY
        self.crash_probability = 0.0
        self.reentry_heat = 0.0

        self.landed = True
        self.crashed = False
        self.status_msg = f"{spec['name']} ON PAD - Fly past 450m to arm Flame-Ball Re-Entry & Auto-Land!"

    @property
    def air_density(self):
        return math.exp(-max(0.0, self.z) / SCALE_HEIGHT)

    def compute_crash_risk(self, surface_z):
        if self.landed or self.crashed:
            return 0.0, 0.0

        height_agl = max(0.01, self.z - surface_z)
        down_speed = max(0.0, -self.vz)
        horiz_speed = math.hypot(self.vgx, self.vgy)
        total_speed = math.hypot(down_speed, horiz_speed)

        if self.vz >= 0.0 and height_agl > 1.5:
            return 0.0, 0.0

        tilt_mag = math.hypot(self.tilt_gx, self.tilt_gy)
        attitude_lag_time = tilt_mag * 0.45 + (0.35 if not self.gear_deployed else 0.0)
        projected_height = max(0.01, height_agl - down_speed * attitude_lag_time)

        target_v = SAFE_LANDING_SPEED * 0.65
        if total_speed <= target_v:
            return 0.0, 0.0

        req_decel = (total_speed**2 - target_v**2) / (2.0 * projected_height)
        risk = req_decel / self.max_upward_accel
        return min(1.0, max(0.0, risk)), req_decel

    def update(self, dt, buildings, particles, audio, is_dragging):
        if is_dragging:
            return
        if self.crashed:
            self.reentry_heat = 0.0
            self.auto_override_active = False
            return

        if pr.is_key_pressed(pr.KEY_G) and not self.landed:
            self.gear_deployed = not self.gear_deployed
            audio.trigger_rcs()
        if pr.is_key_pressed(pr.KEY_T):
            self.sas_enabled = not self.sas_enabled
        if pr.is_key_pressed(pr.KEY_C):
            if self.auto_override_active:
                self.auto_override_active = False
                self.auto_land_enabled = False
            elif not self.landed:
                self.auto_override_active = True
                self.auto_land_enabled = True
        if not self.landed and self.z >= REENTRY_ARM_ALTITUDE:
            self.reached_reentry_altitude = True
            self.auto_land_enabled = True
        sz = buildings.get((int(self.gx), int(self.gy)), 0.0)
        height_agl = max(0.0, self.z - sz)
        self.crash_probability, req_decel = self.compute_crash_risk(sz)
        if self.auto_land_enabled and self.reached_reentry_altitude and not self.landed and self.vz < -0.5 and self.crash_probability >= 0.72:
            self.auto_override_active = True
        elif self.landed:
            self.auto_override_active = False
        if pr.is_key_pressed(pr.KEY_V) and self.auto_override_active:
            self.auto_steer_to_target = not self.auto_steer_to_target
        if self.auto_override_active:
            if height_agl < 9.0 and not self.gear_deployed:
                self.gear_deployed = True
                audio.trigger_rcs()

            if self.auto_steer_to_target:
                dx, dy = self.target_gx - self.gx, self.target_gy - self.gy
                des_vx = max(-3.2, min(3.2, dx * 1.1))
                des_vy = max(-3.2, min(3.2, dy * 1.1))
                desired_tilt_gx = max(-0.42, min(0.42, (des_vx - self.vgx) * 0.18))
                desired_tilt_gy = max(-0.42, min(0.42, (des_vy - self.vgy) * 0.18))
                if height_agl < 1.8:
                    desired_tilt_gx = desired_tilt_gy = 0.0
                err_gx, err_gy = desired_tilt_gx - self.tilt_gx, desired_tilt_gy - self.tilt_gy
                self.vtilt_gx += (err_gx * 16.0 - self.vtilt_gx * 6.5) * dt
                self.vtilt_gy += (err_gy * 16.0 - self.vtilt_gy * 6.5) * dt
            else:
                in_gx = (-1.0 if (pr.is_key_down(pr.KEY_W) or pr.is_key_down(pr.KEY_UP) or pr.is_key_down(pr.KEY_A) or pr.is_key_down(pr.KEY_LEFT)) else 0.0) + (1.0 if (pr.is_key_down(pr.KEY_S) or pr.is_key_down(pr.KEY_DOWN) or pr.is_key_down(pr.KEY_D) or pr.is_key_down(pr.KEY_RIGHT)) else 0.0)
                in_gy = (-1.0 if (pr.is_key_down(pr.KEY_W) or pr.is_key_down(pr.KEY_UP) or pr.is_key_down(pr.KEY_D) or pr.is_key_down(pr.KEY_RIGHT)) else 0.0) + (1.0 if (pr.is_key_down(pr.KEY_S) or pr.is_key_down(pr.KEY_DOWN) or pr.is_key_down(pr.KEY_A) or pr.is_key_down(pr.KEY_LEFT)) else 0.0)
                self.vtilt_gx += in_gx * self.torque * dt
                self.vtilt_gy += in_gy * self.torque * dt
                self.vtilt_gx -= self.vtilt_gx * self.damping * dt
                self.vtilt_gy -= self.vtilt_gy * self.damping * dt
                if in_gx == 0.0 and in_gy == 0.0:
                    self.tilt_gx *= max(0.0, 1.0 - 2.2 * dt)
                    self.tilt_gy *= max(0.0, 1.0 - 2.2 * dt)

            self.tilt_gx = max(-MAX_TILT, min(MAX_TILT, self.tilt_gx + self.vtilt_gx * dt))
            self.tilt_gy = max(-MAX_TILT, min(MAX_TILT, self.tilt_gy + self.vtilt_gy * dt))

            target_descent_speed = min(SAFE_LANDING_SPEED * 0.85, 1.4 + height_agl * 0.85)
            excess_down_speed = (-self.vz) - target_descent_speed

            cos_tilt = max(0.4, math.cos(self.tilt_gx) * math.cos(self.tilt_gy))
            hover_thrust = (self.mass * GRAVITY) / cos_tilt
            correction_thrust = self.mass * (req_decel * 0.88 + excess_down_speed * 5.6)

            desired_throttle = (hover_thrust + correction_thrust) / self.max_thrust
            self.throttle = max(0.0, min(1.0, desired_throttle))
            self.status_msg = f"AUTO-LAND COMPUTER OVERRIDE! (Risk: {int(self.crash_probability * 100)}% -> Landing Rocket)"
        else:
            if pr.is_key_down(pr.KEY_SPACE):
                self.throttle = min(1.0, self.throttle + 2.8 * dt)
            elif pr.is_key_down(pr.KEY_LEFT_SHIFT) or pr.is_key_down(pr.KEY_RIGHT_SHIFT):
                self.throttle = min(1.0, self.throttle + 0.85 * dt)
            elif pr.is_key_down(pr.KEY_LEFT_CONTROL) or pr.is_key_down(pr.KEY_RIGHT_CONTROL):
                self.throttle = max(0.0, self.throttle - 1.2 * dt)
            elif pr.is_key_pressed(pr.KEY_X):
                self.throttle = 0.0
            else:
                self.throttle = max(0.0, self.throttle - 3.0 * dt)

            in_gx, in_gy = 0.0, 0.0
            if pr.is_key_down(pr.KEY_W) or pr.is_key_down(pr.KEY_UP):
                in_gx -= 1.0
                in_gy -= 1.0
            if pr.is_key_down(pr.KEY_S) or pr.is_key_down(pr.KEY_DOWN):
                in_gx += 1.0
                in_gy += 1.0
            if pr.is_key_down(pr.KEY_A) or pr.is_key_down(pr.KEY_LEFT):
                in_gx -= 1.0
                in_gy += 1.0
            if pr.is_key_down(pr.KEY_D) or pr.is_key_down(pr.KEY_RIGHT):
                in_gx += 1.0
                in_gy -= 1.0

            if not self.landed:
                self.vtilt_gx += in_gx * self.torque * dt
                self.vtilt_gy += in_gy * self.torque * dt

                if in_gx != 0.0 or in_gy != 0.0:
                    audio.trigger_rcs()
                    if random.random() < 0.5:
                        particles.append(
                            IsoParticle(
                                self.gx, self.gy, self.z + 0.65,
                                -in_gx * 3.5 + random.uniform(-0.5, 0.5),
                                -in_gy * 3.5 + random.uniform(-0.5, 0.5),
                                random.uniform(-0.4, 0.4),
                                0.18, 3.0, "rcs",
                            )
                        )

                damping = self.damping if self.sas_enabled else 0.45
                self.vtilt_gx -= self.vtilt_gx * damping * dt
                self.vtilt_gy -= self.vtilt_gy * damping * dt

                self.tilt_gx = max(-MAX_TILT, min(MAX_TILT, self.tilt_gx + self.vtilt_gx * dt))
                self.tilt_gy = max(-MAX_TILT, min(MAX_TILT, self.tilt_gy + self.vtilt_gy * dt))

                if self.sas_enabled and in_gx == 0.0 and in_gy == 0.0:
                    self.tilt_gx *= max(0.0, 1.0 - 2.2 * dt)
                    self.tilt_gy *= max(0.0, 1.0 - 2.2 * dt)

        thrust = self.max_thrust * self.throttle if self.throttle > 0.01 else 0.0
        if thrust > 0.0:
            self.spawn_exhaust(particles)

        tx = math.sin(self.tilt_gx)
        ty = math.sin(self.tilt_gy)
        tz = math.cos(self.tilt_gx) * math.cos(self.tilt_gy)
        t_len = math.sqrt(tx * tx + ty * ty + tz * tz)
        tx /= t_len
        ty /= t_len
        tz /= t_len

        speed = math.sqrt(self.vgx**2 + self.vgy**2 + self.vz**2)
        drag_mag = SEA_LEVEL_DRAG * self.air_density * speed
        drag_ax = -self.vgx * drag_mag
        drag_ay = -self.vgy * drag_mag
        drag_az = -self.vz * drag_mag

        downward_speed = max(0.0, -self.vz)
        in_reentry_corridor = (
            self.reached_reentry_altitude
            and not self.landed
            and (11.0 <= self.z <= 44.0)
            and (downward_speed > 9.0)
        )
        if in_reentry_corridor:
            speed_factor = min(1.0, (downward_speed - 9.0) / 14.0)
            corridor_factor = math.sin(((self.z - 11.0) / 33.0) * math.pi)
            target_heat = min(1.0, speed_factor * (0.45 + 0.65 * corridor_factor))
        else:
            target_heat = 0.0

        self.reentry_heat += (target_heat - self.reentry_heat) * min(1.0, 5.5 * dt)

        if self.reentry_heat > 0.08:
            self.spawn_flame_ball_particles(particles)

        agx = (thrust * tx) / self.mass + drag_ax
        agy = (thrust * ty) / self.mass + drag_ay
        az = (thrust * tz) / self.mass - GRAVITY + drag_az

        if self.landed:
            if az > 0.0:
                self.landed = False
                self.reached_reentry_altitude = False
                self.status_msg = "ASCENT - Fly past 450m to arm Flame-Ball Re-Entry & Auto-Land!"
            else:
                self.vgx = self.vgy = self.vz = 0.0
                return

        self.vgx += agx * dt
        self.vgy += agy * dt
        self.vz += az * dt
        self.gx = max(0.5, min(GRID_SIZE - 0.5, self.gx + self.vgx * dt))
        self.gy = max(0.5, min(GRID_SIZE - 0.5, self.gy + self.vgy * dt))
        self.z += self.vz * dt

        surface_z = buildings.get((int(self.gx), int(self.gy)), 0.0)
        if self.z <= surface_z:
            spd = math.sqrt(self.vgx**2 + self.vgy**2 + self.vz**2)
            tilt = math.hypot(self.tilt_gx, self.tilt_gy)
            self.z = surface_z
            self.reentry_heat = 0.0
            if not self.gear_deployed or spd > SAFE_LANDING_SPEED or tilt > SAFE_LANDING_TILT:
                self.crashed = True
                self.throttle = 0.0
                self.auto_override_active = False
                audio.trigger_event("crash")
                self.spawn_explosion(particles)
                self.status_msg = f"CRASHED! ({spd:.1f} m/s) - Press R to reset"
            else:
                was_auto = self.auto_override_active
                self.landed = True
                self.auto_override_active = False
                self.reached_reentry_altitude = False
                self.vgx = self.vgy = self.vz = self.tilt_gx = self.tilt_gy = self.vtilt_gx = self.vtilt_gy = self.throttle = 0.0
                audio.trigger_event("land")
                tag = "[AUTO-LAND SAVED] " if was_auto else ""
                self.status_msg = f"{tag}SAFE LANDING! ({spd:.1f} m/s) - SPACE to relaunch"

    def spawn_exhaust(self, particles):
        for _ in range(int(3 + self.throttle * 5)):
            spd = random.uniform(8.5, 14.5) * (0.35 + 0.65 * self.throttle)
            if self.rocket_type == "quad_lander":
                evgx = self.vgx - math.sin(self.tilt_gx) * spd + random.uniform(-0.35, 0.35)
                evgy = self.vgy - math.sin(self.tilt_gy) * spd + random.uniform(-0.35, 0.35)
                evz = self.vz - spd * 1.15
                particles.append(IsoParticle(self.gx, self.gy, max(0.04, self.z + 0.08), evgx, evgy, evz, random.uniform(0.14, 0.26), random.uniform(4.0, 7.2), "methalox"))
            else:
                side = random.choice((-0.24, 0.0, 0.24))
                evgx = self.vgx - math.sin(self.tilt_gx) * spd + random.uniform(-0.85, 0.85)
                evgy = self.vgy - math.sin(self.tilt_gy) * spd + random.uniform(-0.85, 0.85)
                evz = self.vz - spd * 0.92
                kind = "hydrolox" if side == 0.0 else "srb"
                particles.append(IsoParticle(self.gx + side, self.gy - side, max(0.04, self.z + 0.08), evgx, evgy, evz, random.uniform(0.22, 0.42), random.uniform(5.5, 10.0), kind))
                if self.z < 5.0 and random.random() < 0.72:
                    particles.append(IsoParticle(self.gx + side, self.gy, max(0.04, self.z), evgx * 0.4, evgy * 0.4, evz * 0.3, random.uniform(0.55, 1.1), random.uniform(8.0, 14.5), "smoke"))

    def spawn_flame_ball_particles(self, particles):
        for _ in range(int(4 + self.reentry_heat * 8)):
            ang = random.uniform(0, math.tau)
            rad = random.uniform(0.0, 0.42)
            particles.append(IsoParticle(self.gx + math.cos(ang) * rad, self.gy + math.sin(ang) * rad, self.z + random.uniform(0.1, 1.3), self.vgx * 0.35 + random.uniform(-1.5, 1.5), self.vgy * 0.35 + random.uniform(-1.5, 1.5), self.vz * 0.15 + random.uniform(4.5, 10.5), random.uniform(0.2, 0.42), random.uniform(7.0, 14.0) * (0.5 + 0.5 * self.reentry_heat), "plasma"))

    def spawn_explosion(self, particles):
        for _ in range(65):
            ang = random.uniform(0, math.tau)
            spd = random.uniform(1.5, 9.5)
            particles.append(IsoParticle(self.gx, self.gy, self.z + 0.25, math.cos(ang) * spd, math.sin(ang) * spd, random.uniform(1.0, 9.0), random.uniform(0.5, 1.2), random.uniform(6.0, 14.0), "flame"))

def main():
    pr.init_window(SCREEN_W, SCREEN_H, "2.5D Isometric Rocket: Helipads, Laser Sight & Radar Minimap")
    pr.set_target_fps(60)
    audio, muted = ProceduralAudioEngine(), False
    shader = pr.load_shader_from_memory(pr.ffi.NULL, FRAG_SHADER_SRC)
    loc_base_y = pr.get_shader_location(shader, "baseDepthY")
    loc_min_y = pr.get_shader_location(shader, "minScreenY")
    loc_max_y = pr.get_shader_location(shader, "maxScreenY")
    loc_bias = pr.get_shader_location(shader, "depthBias")
    grass_tex, pad_tex = make_tile_texture(False), make_tile_texture(True)
    tall_bldg_tex, short_bldg_tex = make_building_texture(64), make_building_texture(32)
    textures = {("shuttle_heavy", True): make_shuttle_heavy_texture(True), ("shuttle_heavy", False): make_shuttle_heavy_texture(False), ("quad_lander", True): make_quad_lander_texture(True), ("quad_lander", False): make_quad_lander_texture(False)}
    # Wide 2x2 building complexes so rooftops are spacious and easy to land on!
    building_list = [
        (4, 4, True), (5, 4, True), (4, 5, True), (5, 5, True),
        (21, 4, False), (22, 4, False), (21, 5, False), (22, 5, False),
        (4, 21, False), (5, 21, False), (4, 22, False), (5, 22, False),
        (21, 21, True), (22, 21, True), (21, 22, True), (22, 22, True),
        (10, 18, True), (11, 18, True), (10, 19, True), (11, 19, True),
        (18, 9, False), (19, 9, False), (18, 10, False), (19, 10, False),
        (9, 7, True), (15, 6, False), (7, 15, True), (18, 16, True),
        (12, 22, False), (13, 22, False), (23, 13, True), (6, 11, False),
    ]
    building_heights = {(gx, gy): (64.0 / TILE_H if is_tall else 32.0 / TILE_H) for gx, gy, is_tall in building_list}
    stars = [(random.randint(0, SCREEN_W), random.randint(0, SCREEN_H), random.randint(1, 2)) for _ in range(110)]
    rocket, particles = IsoRocket("quad_lander"), []
    hangar_slots = {"shuttle_heavy": pr.Rectangle(22, 180, 125, 145), "quad_lander": pr.Rectangle(162, 180, 125, 145)}
    dragging_rocket_type = None
    cam_offset_x, cam_offset_y, cam_zoom = 0.0, 0.0, 0.85
    base_y_ptr, min_y_ptr, max_y_ptr, bias_ptr = pr.ffi.new("float *", 0.0), pr.ffi.new("float *", 0.0), pr.ffi.new("float *", 0.0), pr.ffi.new("float *", 0.0)
    def world_to_view(gx, gy, z, offset_y, zoom):
        sx = BASE_ORIGIN_X + cam_offset_x + (gx - gy) * (TILE_W * 0.5) * zoom
        sy = BASE_ORIGIN_Y + ((gx + gy) * (TILE_H * 0.5) - (z * TILE_H)) * zoom + offset_y
        return sx, sy

    def set_depth(ground_screen_y, bias=0.0):
        rl.rlDrawRenderBatchActive()
        base_y_ptr[0], bias_ptr[0] = ground_screen_y, bias
        pr.set_shader_value(shader, loc_base_y, base_y_ptr, pr.SHADER_UNIFORM_FLOAT)
        pr.set_shader_value(shader, loc_bias, bias_ptr, pr.SHADER_UNIFORM_FLOAT)

    while not pr.window_should_close():
        dt = min(pr.get_frame_time(), 0.05)
        mouse_pos = pr.get_mouse_position()
        if pr.is_mouse_button_pressed(pr.MOUSE_BUTTON_LEFT):
            for r_type, rect in hangar_slots.items():
                if pr.check_collision_point_rec(mouse_pos, rect):
                    dragging_rocket_type = r_type
        if dragging_rocket_type is not None and pr.is_mouse_button_released(pr.MOUSE_BUTTON_LEFT):
            pad_sx, pad_sy = world_to_view(PAD_GX, PAD_GY, 0.0, cam_offset_y, cam_zoom)
            if math.hypot(mouse_pos.x - pad_sx, mouse_pos.y - (pad_sy - 20)) <= 150.0 or mouse_pos.x > 320:
                old_t = rocket.rocket_type
                rocket.set_rocket_type(dragging_rocket_type)
                particles.clear()
                audio.trigger_event("land")
                rocket.status_msg = f"SWAPPED! {ROCKET_SPECS[dragging_rocket_type]['name']} on pad ({ROCKET_SPECS[old_t]['name']} in hangar)"
            dragging_rocket_type = None
        override_btn_rect = pr.Rectangle(0, 0, 0, 0)
        if rocket.auto_override_active and not rocket.crashed:
            rsx_btn, rsy_btn = world_to_view(rocket.gx, rocket.gy, rocket.z, cam_offset_y, cam_zoom)
            override_btn_rect = pr.Rectangle(rsx_btn - 88, rsy_btn - 115 * cam_zoom - 26, 176, 24)

        if pr.is_mouse_button_pressed(pr.MOUSE_BUTTON_LEFT) and dragging_rocket_type is None:
            if rocket.auto_override_active and pr.check_collision_point_rec(mouse_pos, override_btn_rect):
                rocket.auto_steer_to_target = not rocket.auto_steer_to_target
                audio.trigger_rcs()
            elif not rocket.auto_override_active and not rocket.crashed:
                mx_r, my_r, mc_r = SCREEN_W - 185, 65, 6
                if mx_r <= mouse_pos.x < mx_r + GRID_SIZE * mc_r and my_r <= mouse_pos.y < my_r + GRID_SIZE * mc_r:
                    rocket.target_gx = int((mouse_pos.x - mx_r) // mc_r) + 0.5
                    rocket.target_gy = int((mouse_pos.y - my_r) // mc_r) + 0.5
                    audio.trigger_rcs()
                    rocket.status_msg = f"MISSION TARGET SET: ({rocket.target_gx:.1f}, {rocket.target_gy:.1f})"
                elif mouse_pos.x > 305:
                    best_d, best_g = 42.0, None
                    for gx_i in range(GRID_SIZE):
                        for gy_i in range(GRID_SIZE):
                            tz_i = building_heights.get((gx_i, gy_i), 0.0)
                            tsx, tsy = world_to_view(gx_i + 0.5, gy_i + 0.5, tz_i, cam_offset_y, cam_zoom)
                            d_m = math.hypot(mouse_pos.x - tsx, mouse_pos.y - tsy)
                            if d_m < best_d:
                                best_d, best_g = d_m, (gx_i + 0.5, gy_i + 0.5)
                    if best_g is not None:
                        rocket.target_gx, rocket.target_gy = best_g
                        audio.trigger_rcs()
                        kind_t = "ROOFTOP HELIPAD" if (int(best_g[0]), int(best_g[1])) in building_heights else "TERRAIN TILE"
                        rocket.status_msg = f"MISSION WAYPOINT ({kind_t}) SET: ({best_g[0]:.1f}, {best_g[1]:.1f})"

        if pr.is_key_pressed(pr.KEY_M): muted = not muted
        if pr.is_key_pressed(pr.KEY_R):
            rocket.reset()
            particles.clear()
        rocket.update(dt, building_heights, particles, audio, dragging_rocket_type is not None)
        particles = [p for p in particles if p.update(dt)]
        pan_val = ((BASE_ORIGIN_X + cam_offset_x + (rocket.gx - rocket.gy) * (TILE_W * 0.5) * cam_zoom) / SCREEN_W) * 2.0 - 1.0
        audio.update(rocket.throttle, rocket.reentry_heat, rocket.auto_override_active, rocket.crash_probability, muted, rocket.rocket_type, rocket.air_density, pan_val)

        smooth = 1.0 - math.exp(-10.0 * dt)
        raw_sx, raw_sy = world_to_view(rocket.gx, rocket.gy, rocket.z, 0.0, cam_zoom)
        cur_sx = raw_sx + cam_offset_x
        target_cx = cam_offset_x
        if cur_sx < 70.0:
            target_cx += 70.0 - cur_sx
        elif cur_sx > SCREEN_W - 70.0:
            target_cx -= cur_sx - (SCREEN_W - 70.0)
        cam_offset_x += (target_cx - cam_offset_x) * smooth
        target_cy = max(0.0, SCREEN_H * 0.54 - raw_sy)
        cam_offset_y += (target_cy - cam_offset_y) * smooth
        mag = rocket.reentry_heat * 3.8 if rocket.reentry_heat > 0.25 else 0.0
        shake_x, shake_y = random.uniform(-mag, mag), random.uniform(-mag, mag)
        eff_y = cam_offset_y + shake_y
        min_y_ptr[0], max_y_ptr[0] = 80.0 + eff_y, 820.0 + eff_y
        pr.set_shader_value(shader, loc_min_y, min_y_ptr, pr.SHADER_UNIFORM_FLOAT)
        pr.set_shader_value(shader, loc_max_y, max_y_ptr, pr.SHADER_UNIFORM_FLOAT)
        pr.begin_drawing()
        rl.rlDisableDepthTest()
        rl.rlEnableDepthMask()
        rl.rlClearScreenBuffers()
        rl.rlEnableDepthTest()
        rl.rlDisableDepthMask()
        sf = min(1.0, rocket.z / 75.0)
        pr.draw_rectangle(0, 0, SCREEN_W, SCREEN_H, lerp_color(pr.Color(26, 44, 74, 255), pr.Color(5, 7, 14, 255), sf))
        if sf > 0.12:
            sa = int(235 * min(1.0, (sf - 0.12) / 0.6))
            for sx, sy, sr in stars:
                pr.draw_circle(sx, int((sy + eff_y * 0.15) % SCREEN_H), sr, pr.Color(230, 235, 255, sa))
        rl.rlDrawRenderBatchActive()
        rl.rlEnableDepthMask()
        pr.begin_shader_mode(shader)
        tw, th = TILE_W * cam_zoom, TILE_H * cam_zoom
        last_depth_row = -99999
        for diag in range(GRID_SIZE * 2 - 1):
            for gx in range(max(0, diag - GRID_SIZE + 1), min(GRID_SIZE, diag + 1)):
                gy = diag - gx
                sx, sy = world_to_view(gx + 0.5, gy + 0.5, 0.0, eff_y, cam_zoom)
                if -th <= sy <= SCREEN_H + th and -tw <= sx <= SCREEN_W + tw:
                    row_y = int(sy)
                    if row_y != last_depth_row:
                        set_depth(sy, 0.025)
                        last_depth_row = row_y
                    tx = pad_tex if (gx == int(PAD_GX) and gy == int(PAD_GY)) else grass_tex
                    pr.draw_texture_pro(tx, pr.Rectangle(0, 0, TILE_W, TILE_H), pr.Rectangle(sx + shake_x - tw * 0.5, sy - th * 0.5, tw, th), pr.Vector2(0, 0), 0.0, pr.WHITE)
        for gx, gy, is_tall in building_list:
            tex = tall_bldg_tex if is_tall else short_bldg_tex
            sx, sy = world_to_view(gx + 0.5, gy + 0.5, 0.0, eff_y, cam_zoom)
            bw, bh = tex.width * cam_zoom, tex.height * cam_zoom
            if -bh <= sy <= SCREEN_H + bh:
                set_depth(sy, 0.0)
                pr.draw_texture_pro(tex, pr.Rectangle(0, 0, tex.width, tex.height), pr.Rectangle(sx + shake_x - bw * 0.5, sy + th * 0.5 - bh, bw, bh), pr.Vector2(0, 0), 0.0, pr.WHITE)
        if not rocket.crashed:
            _, gsy = world_to_view(rocket.gx, rocket.gy, 0.0, eff_y, cam_zoom)
            rsx, rsy = world_to_view(rocket.gx, rocket.gy, rocket.z, eff_y, cam_zoom)
            r_tex = textures[(rocket.rocket_type, rocket.gear_deployed)]
            rw, rh = r_tex.width * cam_zoom, r_tex.height * cam_zoom
            on_roof = building_heights.get((int(rocket.gx), int(rocket.gy)), 0.0) > 0.0
            set_depth(gsy + (TILE_H * cam_zoom if on_roof else 0.0), -0.004)
            pr.draw_texture_pro(r_tex, pr.Rectangle(0, 0, r_tex.width, r_tex.height), pr.Rectangle(rsx + shake_x, rsy, rw, rh), pr.Vector2(rw * 0.5, rh - 2), math.degrees(rocket.tilt_gx - rocket.tilt_gy) * 0.85, lerp_color(pr.WHITE, pr.Color(255, 165, 95, 255), rocket.reentry_heat * 0.75))
        rl.rlDrawRenderBatchActive()
        pr.end_shader_mode()
        rl.rlDisableDepthMask()
        if not rocket.crashed:
            sz = building_heights.get((int(rocket.gx), int(rocket.gy)), 0.0)
            shx, shy = world_to_view(rocket.gx, rocket.gy, sz, eff_y, cam_zoom)
            rsx, rsy = world_to_view(rocket.gx, rocket.gy, rocket.z, eff_y, cam_zoom)
            # Vertical Drop-Laser Sight from rocket nozzle down to exact landing spot!
            is_rooftop = sz > 0.0
            laser_col = pr.Color(80, 255, 140, 170) if is_rooftop else pr.Color(255, 220, 80, 140)
            pr.draw_line(int(rsx + shake_x), int(rsy), int(shx + shake_x), int(shy), laser_col)
            pr.draw_ellipse_lines(int(shx + shake_x), int(shy), 18.0 * cam_zoom, 9.0 * cam_zoom, laser_col)
            sc = max(0.25, 1.0 / (1.0 + max(0.0, rocket.z - sz) * 0.22))
            pr.draw_ellipse(int(shx + shake_x), int(shy), 22.0 * sc * cam_zoom, 11.0 * sc * cam_zoom, pr.Color(10, 14, 20, int(200 * sc)))
            if rocket.landed:
                pr.draw_ellipse_lines(int(shx + shake_x), int(shy), 24.0 * cam_zoom, 12.0 * cam_zoom, pr.Color(80, 255, 140, 180))
            if rocket.reentry_heat > 0.05:
                h, p = rocket.reentry_heat, 1.0 + 0.14 * math.sin(pr.get_time() * 42.0)
                pr.draw_circle(int(rsx + shake_x), int(rsy - 32 * cam_zoom), 46.0 * cam_zoom * p * (0.55 + 0.45 * h), pr.Color(255, 70, 15, int(130 * h)))
                pr.draw_circle(int(rsx + shake_x), int(rsy - 28 * cam_zoom), 32.0 * cam_zoom * p * (0.55 + 0.45 * h), pr.Color(255, 165, 30, int(175 * h)))
        particles.sort(key=lambda pt: pt.gx + pt.gy)
        for pt in particles:
            psx, psy = world_to_view(pt.gx, pt.gy, pt.z, eff_y, cam_zoom)
            t = max(0.0, pt.life / pt.max_life)
            if pt.kind == "smoke": col = pr.Color(215, 220, 228, int(120 * t))
            elif pt.kind == "rcs": col = pr.Color(235, 245, 255, int(190 * t))
            elif pt.kind == "methalox": col = pr.Color(int(145 + 110 * t), int(185 + 70 * t), 255, int(245 * t))
            elif pt.kind == "hydrolox": col = pr.Color(int(180 + 75 * t), int(220 + 35 * t), 255, int(210 * t))
            else: col = pr.Color(255, int(215 * t), int(65 * t * t), int(250 * t))
            pr.draw_circle(int(psx + shake_x), int(psy), pt.size * cam_zoom, col)
        rl.rlEnableDepthMask()
        rl.rlDisableDepthTest()
        # Draw Mission Target Waypoint Beacon on Map
        tz_tgt = building_heights.get((int(rocket.target_gx), int(rocket.target_gy)), 0.0)
        wsx, wsy = world_to_view(rocket.target_gx, rocket.target_gy, tz_tgt, eff_y, cam_zoom)
        if -40 <= wsy <= SCREEN_H + 40:
            pulse_w = 1.0 + 0.15 * math.sin(pr.get_time() * 6.0)
            pr.draw_ellipse_lines(int(wsx + shake_x), int(wsy), 24.0 * cam_zoom * pulse_w, 12.0 * cam_zoom * pulse_w, pr.SKYBLUE)
            pr.draw_line(int(wsx + shake_x), int(wsy), int(wsx + shake_x), int(wsy - 26), pr.SKYBLUE)
            pr.draw_text("TARGET", int(wsx + shake_x - 22), int(wsy - 40), 12, pr.SKYBLUE)

        # Overhead Interactive Guidance Toggle Badge during Computer Override
        if rocket.auto_override_active and not rocket.crashed:
            rsx_b, rsy_b = world_to_view(rocket.gx, rocket.gy, rocket.z, eff_y, cam_zoom)
            bx, by = int(rsx_b + shake_x - 88), int(rsy_b - 115 * cam_zoom - 26)
            b_col = pr.Color(20, 130, 85, 235) if rocket.auto_steer_to_target else pr.Color(195, 110, 20, 235)
            pr.draw_rectangle(bx, by, 176, 24, b_col)
            pr.draw_rectangle_lines(bx, by, 176, 24, pr.YELLOW)
            lbl = "[V] AUTO-PAD: ON" if rocket.auto_steer_to_target else "[V] STEER: MANUAL"
            pr.draw_text(lbl, bx + 10, by + 5, 13, pr.RAYWHITE)

        if rocket.auto_override_active and not rocket.crashed:
            rsx_b, rsy_b = world_to_view(rocket.gx, rocket.gy, rocket.z, eff_y, cam_zoom)
            bx, by = int(rsx_b + shake_x - 88), int(rsy_b - 115 * cam_zoom - 26)
            b_col = pr.Color(20, 130, 85, 235) if rocket.auto_steer_to_target else pr.Color(195, 110, 20, 235)
            pr.draw_rectangle(bx, by, 176, 24, b_col)
            pr.draw_rectangle_lines(bx, by, 176, 24, pr.YELLOW)
            lbl = "[V] AUTO-PAD: ON" if rocket.auto_steer_to_target else "[V] STEER: MANUAL"
            pr.draw_text(lbl, bx + 10, by + 5, 13, pr.RAYWHITE)

        # Top-Right Top-Down Radar Minimap (Shows all 4 2x2 buildings, pad & live rocket dot!)
        mx, my, mcell = SCREEN_W - 185, 65, 6
        pr.draw_rectangle(mx - 8, my - 24, GRID_SIZE * mcell + 16, GRID_SIZE * mcell + 32, pr.Color(14, 20, 32, 220))
        pr.draw_rectangle_lines(mx - 8, my - 24, GRID_SIZE * mcell + 16, GRID_SIZE * mcell + 32, pr.SKYBLUE)
        pr.draw_text("RADAR MAP (Top View)", mx - 2, my - 19, 13, pr.SKYBLUE)
        for gx in range(GRID_SIZE):
            for gy in range(GRID_SIZE):
                c = pr.Color(165, 115, 85, 255) if (gx, gy) in building_heights else (pr.YELLOW if (gx == int(PAD_GX) and gy == int(PAD_GY)) else pr.Color(55, 105, 52, 255))
                pr.draw_rectangle(mx + gx * mcell, my + gy * mcell, mcell - 1, mcell - 1, c)
        tx_r, ty_r = int(mx + rocket.target_gx * mcell), int(my + rocket.target_gy * mcell)
        pr.draw_circle_lines(tx_r, ty_r, 5, pr.SKYBLUE)
        rx, ry = int(mx + rocket.gx * mcell), int(my + rocket.gy * mcell)
        pr.draw_circle(rx, ry, 4, pr.RED)
        pr.draw_line(rx, ry, int(rx + rocket.vgx * 3), int(ry + rocket.vgy * 3), pr.WHITE)
        # Left HUD & Hangar
        pr.draw_rectangle(15, 15, 285, 320, pr.Color(14, 20, 32, 225))
        sz_now = building_heights.get((int(rocket.gx), int(rocket.gy)), 0.0)
        pr.draw_text(f"ALT: {rocket.z * 10:5.1f}m | AGL: {(rocket.z - sz_now) * 10:5.1f}m", 24, 24, 15, pr.RAYWHITE)
        pr.draw_text(f"TARGET: {'BUILDING ROOF!' if sz_now > 0 else 'GROUND / PAD'}", 24, 48, 15, pr.GREEN if sz_now > 0 else pr.YELLOW)
        pr.draw_text(f"RE-ENTRY: {'ARMED (>450m)' if rocket.reached_reentry_altitude else 'STANDBY (<450m)'}", 24, 72, 15, pr.GREEN if rocket.reached_reentry_altitude else pr.GRAY)
        pr.draw_text(f"AUTO-LAND [C]: {'ACTIVE!' if rocket.auto_override_active else ('ARMED' if rocket.reached_reentry_altitude and rocket.auto_land_enabled else 'LOCKED')}", 24, 96, 15, pr.RED if rocket.auto_override_active else pr.SKYBLUE)
        pr.draw_text(f"RISK: {int(rocket.crash_probability * 100):3d}% | GEAR [G]: {'DN' if rocket.gear_deployed else 'UP'} | AUDIO [M]", 24, 120, 14, pr.ORANGE)
        pr.draw_text("HANGAR (Drag to Pad to Swap):", 24, 154, 14, pr.SKYBLUE)
        for rt, rc in hangar_slots.items():
            pr.draw_rectangle_rec(rc, pr.Color(22, 30, 46, 235))
            pr.draw_rectangle_lines_ex(rc, 2.0, pr.YELLOW if rocket.rocket_type == rt else pr.GRAY)
            tx = textures[(rt, True)]
            pr.draw_texture(tx, int(rc.x + 62 - tx.width * 0.5), 188, pr.WHITE)
            pr.draw_text("Shuttle" if rt == "shuttle_heavy" else "QuadLander", int(rc.x + 16), 288, 14, pr.RAYWHITE)
            pr.draw_text("ON PAD" if rocket.rocket_type == rt else "DRAG ME", int(rc.x + 16), 306, 12, pr.GREEN if rocket.rocket_type == rt else pr.LIGHTGRAY)
        if dragging_rocket_type is not None:
            dt_tex = textures[(dragging_rocket_type, True)]
            pr.draw_texture(dt_tex, int(mouse_pos.x - dt_tex.width * 0.5), int(mouse_pos.y - dt_tex.height * 0.5), pr.Color(255, 255, 255, 210))
        if rocket.auto_override_active:
            pr.draw_rectangle(315, 56, 470, 32, pr.Color(185, 35, 35, 225))
            pr.draw_text("COMPUTER OVERRIDE: EXECUTING AUTO-LANDING!", 330, 64, 16, pr.RAYWHITE)
        pr.draw_text(rocket.status_msg, 315, 24, 15, pr.YELLOW)
        pr.draw_text("DRAG Hangar Rockets | SPACE: Thrust | WASD: Tilt | G: Gear | C: Auto-Land | M: Mute | R: Reset", 15, SCREEN_H - 24, 14, pr.LIGHTGRAY)
        pr.end_drawing()
    audio.close()
    pr.close_window()

if __name__ == "__main__":
    main()
