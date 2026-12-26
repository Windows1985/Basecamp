"""
Touchscreen UI for Basecamp -- 240x320 ILI9341 SPI panel with XPT2046 touch.

Layouts are drawn with pygame into a 240x320 portrait surface. In mock mode that
surface is shown in a desktop window; on the Pi it is sent to the panel over SPI
with luma.lcd, and SDL itself never needs a display.

sleepmode.py drives this module by calling:
  screen.tick()                -- every second (clock / animation update)
  screen.get_pending_action()  -- about 20 times a second (touch result or None)

    python server/screen.py --demo   # cycle through the layouts in a window
    python server/screen.py --test   # on the Pi: colours, text and live touch
"""
import argparse
import logging
import os
import sys
import time
from datetime import timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from server import config
from server.db import connect
from server.timeutil import local_hhmm, utc_iso, utcnow

log = logging.getLogger("screen")

# ── Color palette (all RGB tuples) ─────────────────────────────────────────────
_BG          = (5,   8,  16)
_WHITE       = (255, 255, 255)
_MUTED       = (153, 153, 153)   # 60 % white
_SECONDARY   = (102, 102, 102)   # 40 % white
_TEAL        = (0,   229, 160)
_AMBER       = (245, 166,  35)
_RED         = (255,  77, 109)
_CARD_BG     = (13,  17,  23)
_BORDER      = (26,  31,  46)
_TIMEOUT_BAR = (77,  77,  77)   # ~30 % white

# Component score accent colours
_ARCH_CLR = (123, 143, 247)
_CONT_CLR = _TEAL
_BRTH_CLR = (74,  144, 217)
_ENV_CLR  = _AMBER


def _score_color(score: float):
    if score >= config.GLOW_GREEN_THRESHOLD:
        return _TEAL
    if score >= config.GLOW_AMBER_THRESHOLD:
        return _AMBER
    return _RED


# ── Optional imports ───────────────────────────────────────────────────────────
try:
    import pygame as _pg
    _PYGAME_OK = True
except ImportError:
    _pg = None
    _PYGAME_OK = False

try:
    from PIL import Image as _PILImage
    _PIL_OK = True
except ImportError:
    _PIL_OK = False

_DAYS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
_MONTHS = ("JAN", "FEB", "MAR", "APR", "MAY", "JUN",
           "JUL", "AUG", "SEP", "OCT", "NOV", "DEC")


def _clock_and_date():
    """('22:41', 'TUE 09 JUN') in local time."""
    now = time.localtime()
    return (time.strftime("%H:%M", now),
            f"{_DAYS[now.tm_wday]} {now.tm_mday:02d} {_MONTHS[now.tm_mon - 1]}")


# ── Hardware ──────────────────────────────────────────────────────────────────

class Panel:
    """The ILI9341 and its backlight, through luma.lcd."""

    def __init__(self):
        from luma.core.interface.serial import spi
        from luma.lcd.device import ili9341

        serial = spi(
            port=config.SCREEN_SPI_PORT, device=config.SCREEN_SPI_DEVICE,
            gpio_DC=config.SCREEN_DC_PIN, gpio_RST=config.SCREEN_RESET_PIN,
            bus_speed_hz=32_000_000,
        )
        # luma only knows this panel as 320x240 landscape, so show() turns the
        # picture. gpio_LIGHT must be given: its default is GPIO 18, which is the
        # microphone's clock.
        self._device = ili9341(serial, width=320, height=240,
                               gpio_LIGHT=config.SCREEN_BACKLIGHT_PIN, active_low=False)
        self._device.backlight(False)

    def show(self, image):
        """Display a 240x320 RGB image."""
        turn = 270 if config.SCREEN_ROTATION == 180 else 90
        self._device.display(image.rotate(turn, expand=True))

    def backlight(self, on):
        self._device.backlight(bool(on))

    def close(self):
        self._device.cleanup()


class TouchPanel:
    """XPT2046 resistive touch controller on the second SPI chip select."""

    _READ_X, _READ_Y = 0xD0, 0x90
    _SAMPLES = 5

    def __init__(self):
        import RPi.GPIO as GPIO
        import spidev

        self._gpio = GPIO
        GPIO.setmode(GPIO.BCM)
        GPIO.setup(config.TOUCH_IRQ_PIN, GPIO.IN, pull_up_down=GPIO.PUD_UP)
        self._spi = spidev.SpiDev()
        self._spi.open(config.SCREEN_SPI_PORT, 1 if config.TOUCH_CS_PIN == 7 else 0)
        self._spi.max_speed_hz = 1_000_000
        self._down = False

    def _sample(self, command):
        """Median of several 12-bit conversions; single ones are noisy."""
        values = []
        for _ in range(self._SAMPLES):
            _, high, low = self._spi.xfer2([command, 0, 0])
            values.append(((high << 8) | low) >> 3)
        return sorted(values)[self._SAMPLES // 2]

    def poll(self):
        """(x, y) on the screen once per tap, at the moment the finger lands."""
        down = self._gpio.input(config.TOUCH_IRQ_PIN) == self._gpio.LOW
        landed = down and not self._down
        self._down = down
        if not landed:
            return None
        time.sleep(0.01)   # let the contact settle
        return raw_to_screen(self._sample(self._READ_X), self._sample(self._READ_Y))

    def close(self):
        self._spi.close()


def raw_to_screen(raw_x, raw_y):
    """Controller coordinates (0-4095) -> pixel in the 240x320 portrait picture."""
    if config.TOUCH_SWAP_XY:
        raw_x, raw_y = raw_y, raw_x
    fx = (raw_x - config.TOUCH_X_MIN) / (config.TOUCH_X_MAX - config.TOUCH_X_MIN)
    fy = (raw_y - config.TOUCH_Y_MIN) / (config.TOUCH_Y_MAX - config.TOUCH_Y_MIN)
    upside_down = config.SCREEN_ROTATION == 180
    if config.TOUCH_INVERT_X != upside_down:
        fx = 1 - fx
    if config.TOUCH_INVERT_Y != upside_down:
        fy = 1 - fy
    width, height = config.SCREEN_WIDTH, config.SCREEN_HEIGHT
    return (int(min(max(fx, 0), 1) * (width - 1)), int(min(max(fy, 0), 1) * (height - 1)))


# ── Screen ────────────────────────────────────────────────────────────────────

class BasecampScreen:
    """
    Manages the 240×320 touchscreen display and touch input.

    Parameters
    ----------
    mock    : True renders to a 2× pygame window; False drives the SPI display
    db_path : SQLite path for IDLE sensor readings (defaults to config.DB_PATH)

    Without pygame, or without the panel, everything still runs but nothing shows.
    """

    W = 240
    H = 320
    _BEDTIME_TIMEOUT_S = 300.0   # 5 minutes

    def __init__(self, mock: bool = False, db_path: str = None):
        self.mock      = mock
        self._db_path  = db_path
        self._headless = False

        # pygame surfaces
        self._surface = None   # 240×320 offscreen (always rendered to)
        self._window  = None   # actual display window

        # Backlight
        self._backlight = False

        # Layout state
        self._current_layout    = None   # 'idle' | 'bedtime_prompt' | 'morning' | None
        self._prompt_start_time = None   # monotonic when BEDTIME_PROMPT shown
        self._dot_idx           = 0      # loading animation frame

        # Morning display data
        self._session_data = {}
        self._score        = None
        self._loading      = True

        # Sensor reading cache for IDLE
        self._last_sensor_mono = 0.0
        self._sensor_cache     = None

        # Action / touch queues
        self._touch_queue    : list = []   # (x, y) from simulate_touch()
        self._pending_actions: list = []   # resolved action strings

        # Real hardware; None in mock mode or if it failed to start
        self._panel = None
        self._touch = None
        self._last_frame = None
        self._fonts = {}

        self._init_pygame()
        self._init_hardware()

    # ── Initialisation ────────────────────────────────────────────────────────

    def _init_pygame(self):
        if not _PYGAME_OK:
            log.warning("pygame unavailable -- BasecampScreen running headless")
            self._headless = True
            return
        try:
            if not self.mock:
                os.environ["SDL_VIDEODRIVER"] = "dummy"   # the panel is not an SDL display
            _pg.init()
            self._surface = _pg.Surface((self.W, self.H))
            self._surface.fill(_BG)
            if self.mock:
                scale = config.SCREEN_MOCK_SCALE
                self._window = _pg.display.set_mode((self.W * scale, self.H * scale))
                _pg.display.set_caption("Basecamp Display")
        except Exception as e:
            log.error("pygame init failed: %s", e)
            self._headless = True

    def _init_hardware(self):
        if self.mock:
            return
        try:
            self._panel = Panel()
        except Exception as e:
            log.error("Display unavailable: %s", e)
        try:
            self._touch = TouchPanel()
        except Exception as e:
            log.error("Touch unavailable: %s", e)

    # ── Font helpers ──────────────────────────────────────────────────────────

    def _font(self, size: int, bold: bool = False, mono: bool = False):
        if self._headless:
            return None
        key = (size, bold, mono)
        if key not in self._fonts:
            try:
                self._fonts[key] = _pg.font.SysFont(
                    "dejavusansmono,monospace" if mono else "dejavusans,sans", size, bold=bold)
            except Exception:
                self._fonts[key] = _pg.font.Font(None, size)
        return self._fonts[key]

    # ── Backlight ─────────────────────────────────────────────────────────────

    def _set_backlight(self, on):
        self._backlight = on
        if self.mock:
            print(f"[BACKLIGHT {'ON' if on else 'OFF'}]")
        elif self._panel:
            try:
                self._panel.backlight(on)
            except Exception as e:
                log.warning("Backlight error: %s", e)

    def turn_on(self):
        """Switch backlight on."""
        self._set_backlight(True)

    def turn_off(self):
        """Switch backlight off and clear display to black."""
        self._set_backlight(False)
        self._current_layout = None
        if not self._headless:
            self._surface.fill(_BG)
            self._flush()

    # ── Display flush ─────────────────────────────────────────────────────────

    def _flush(self):
        """Push the 240x320 surface to the window or the panel."""
        if self._headless:
            return
        try:
            if self._window:
                _pg.transform.scale(self._surface, self._window.get_size(), self._window)
                _pg.display.flip()
            elif self._panel and _PIL_OK:
                raw = _pg.image.tostring(self._surface, "RGB")
                if raw != self._last_frame:   # a full frame takes ~60 ms on the SPI bus
                    self._panel.show(_PILImage.frombytes("RGB", (self.W, self.H), raw))
                    self._last_frame = raw
        except Exception as e:
            log.warning("Flush error: %s", e)

    # ── Drawing primitives ────────────────────────────────────────────────────

    def _rounded_rect(self, surf, color, rect, radius=8, border_color=None, border=0):
        try:
            _pg.draw.rect(surf, color, rect, border_radius=radius)
            if border and border_color:
                _pg.draw.rect(surf, border_color, rect, border, border_radius=radius)
        except Exception:
            _pg.draw.rect(surf, color, rect)

    def _text(self, surf, text: str, font, color,
              center=None, topleft=None, topright=None):
        if font is None or surf is None:
            return
        try:
            img  = font.render(str(text), True, color)
            rect = img.get_rect()
            if center:
                rect.center = center
            elif topleft:
                rect.topleft = topleft
            elif topright:
                rect.topright = topright
            surf.blit(img, rect)
        except Exception:
            pass

    def _wrap(self, text: str, font, max_px: int, max_lines: int) -> list:
        """Break text into at most max_lines lines, ending in '...' if it was cut."""
        lines, line, words = [], "", str(text).split()
        for word in words:
            candidate = f"{line} {word}".strip()
            if not line or font.size(candidate)[0] <= max_px:
                line = candidate
                continue
            if len(lines) == max_lines - 1:
                while line and font.size(line + "...")[0] > max_px:
                    line = line[:-1]
                return lines + [line + "..."]
            lines.append(line)
            line = word
        return lines + [line]

    # ── Sensor data ───────────────────────────────────────────────────────────

    def _sensor_values(self):
        """
        Latest (co2_ppm, temp_c, humidity_pct), re-read every 30 s.

        None for anything missing or older than 10 minutes: a stopped logger must
        show as dashes, not as yesterday's air.
        """
        mono = time.monotonic()
        if self._sensor_cache is None or mono - self._last_sensor_mono >= 30.0:
            self._last_sensor_mono = mono
            self._sensor_cache = (None, None, None)
            try:
                with connect(self._db_path or config.DB_PATH) as conn:
                    row = conn.execute(
                        "SELECT co2_ppm, temperature, humidity FROM sensor_readings "
                        "WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT 1",
                        (utc_iso(utcnow() - timedelta(minutes=10)),),
                    ).fetchone()
                if row:
                    self._sensor_cache = tuple(row)
            except Exception as e:
                log.debug("Sensor read failed: %s", e)
        return self._sensor_cache

    # ── Layout: IDLE ──────────────────────────────────────────────────────────

    def show_idle(self):
        """Render the IDLE layout (clock + environment readings)."""
        self._current_layout = "idle"
        self._render_idle()

    def _render_idle(self):
        if self._headless:
            return
        try:
            surf = self._surface
            surf.fill(_BG)

            time_str, date_str = _clock_and_date()

            f_time  = self._font(48, bold=True, mono=True)
            f_date  = self._font(11)
            f_val   = self._font(18, mono=True)
            f_label = self._font(11)
            f_brand = self._font(9)

            # Time and date -- upper half
            self._text(surf, time_str, f_time, _WHITE, center=(self.W // 2, 75))
            self._text(surf, date_str, f_date, _MUTED, center=(self.W // 2, 108))

            # Thin divider
            _pg.draw.line(surf, _BORDER, (20, 130), (220, 130), 1)

            # Sensor values
            co2, temp, hum = self._sensor_values()
            co2_clr = _WHITE if (co2 or 0) <= 800 else (_AMBER if co2 <= 1200 else _RED)
            temp_clr = _WHITE if temp is None or 18 <= temp <= 21 else _AMBER

            def show(value, spec, unit=""):
                return "--" if value is None else f"{value:{spec}}{unit}"

            cols   = (45, 120, 195)
            labels = ("CO2", "TEMP", "HUM")
            vals   = (show(co2, ".0f"), show(temp, ".1f", "°"), show(hum, ".0f", "%"))
            colors = (co2_clr, temp_clr, _WHITE)

            for cx, lbl, val, clr in zip(cols, labels, vals, colors):
                self._text(surf, lbl, f_label, _SECONDARY, center=(cx, 158))
                self._text(surf, val, f_val,   clr,        center=(cx, 180))

            # Brand watermark
            self._text(surf, "basecamp", f_brand, _SECONDARY, center=(self.W // 2, 310))

            self._flush()
        except Exception as e:
            log.error("IDLE render error: %s", e)

    # ── Layout: BEDTIME_PROMPT ────────────────────────────────────────────────

    def show_bedtime_prompt(self):
        """
        Render the BEDTIME_PROMPT layout and start the 5-minute timeout.
        Non-blocking -- caller polls get_pending_action() for 'yes'/'not_yet'/'timeout'.
        """
        self._current_layout    = "bedtime_prompt"
        self._prompt_start_time = time.monotonic()
        self._render_bedtime_prompt()

    def _render_bedtime_prompt(self):
        if self._headless:
            return
        try:
            surf = self._surface
            surf.fill(_BG)

            time_str, date_str = _clock_and_date()

            f_time = self._font(48, bold=True, mono=True)
            f_date = self._font(11)
            f_ask  = self._font(16)
            f_btn  = self._font(13)
            f_yes  = self._font(16, bold=True)

            # Time (centred y=40) and date (y=72)
            self._text(surf, time_str, f_time, _WHITE, center=(self.W // 2, 40))
            self._text(surf, date_str, f_date, _MUTED, center=(self.W // 2, 72))

            # Question
            self._text(surf, "Ready to sleep?", f_ask, _WHITE, center=(self.W // 2, 120))

            # Separator
            _pg.draw.line(surf, _BORDER, (20, 155), (220, 155), 1)

            # NOT YET button -- y=170..220
            ny_rect = _pg.Rect(20, 170, 200, 50)
            self._rounded_rect(surf, _CARD_BG, ny_rect, radius=8,
                               border_color=_BORDER, border=1)
            self._text(surf, "NOT YET", f_btn, _MUTED, center=ny_rect.center)

            # YES button -- y=235..300
            yes_rect = _pg.Rect(20, 235, 200, 65)
            self._rounded_rect(surf, _TEAL, yes_rect, radius=8)
            self._text(surf, "YES", f_yes, _BG, center=yes_rect.center)

            # Timeout bar: drains from full width (0 s) to empty (300 s)
            if self._prompt_start_time is not None:
                elapsed  = time.monotonic() - self._prompt_start_time
                fraction = max(0.0, 1.0 - elapsed / self._BEDTIME_TIMEOUT_S)
                bar_w    = int(self.W * fraction)
                if bar_w > 0:
                    _pg.draw.rect(surf, _TIMEOUT_BAR, _pg.Rect(0, 315, bar_w, 5))

            self._flush()
        except Exception as e:
            log.error("BEDTIME_PROMPT render error: %s", e)

    # ── Layout: MORNING ───────────────────────────────────────────────────────

    def show_morning(self, session_data: dict):
        """
        Render the MORNING layout.

        session_data keys: score, duration_hours, bed_entry, bed_exit (stored UTC
        timestamps), architecture_score, continuity_score, breathing_score,
        environment_score, positive_factors, negative_factors, message.

        Without a score: the loading animation, or `message` if there is one.
        """
        self._current_layout = "morning"
        self._session_data   = session_data
        self._score          = session_data.get("score")
        self._loading        = self._score is None and not session_data.get("message")
        self._render_morning()

    def update_morning_score(self, score, session_data: dict):
        """Switch from the loading state to the result once the pipeline is done."""
        self.show_morning({"message": "No score for this night", **session_data, "score": score})

    def _render_morning(self):
        if self._headless:
            return
        try:
            self._surface.fill(_BG)
            if self._score is None:
                self._render_morning_without_score()
            else:
                self._render_morning_score()
            self._flush()
        except Exception as e:
            log.error("MORNING render error: %s", e)

    def _times(self):
        d = self._session_data
        return f"{local_hhmm(d.get('bed_entry'))} - {local_hhmm(d.get('bed_exit'))}"

    def _render_morning_without_score(self):
        surf, mid = self._surface, self.W // 2
        if self._loading:
            self._text(surf, "Calculating...", self._font(16), _MUTED, center=(mid, 130))
            for i in range(3):
                _pg.draw.circle(surf, _TEAL if i == self._dot_idx else _BORDER,
                                (mid - 20 + 20 * i, 162), 4)
        else:
            font = self._font(15)
            for i, line in enumerate(
                    self._wrap(self._session_data["message"], font, self.W - 40, 3)):
                self._text(surf, line, font, _AMBER, center=(mid, 120 + 20 * i))
        dur = self._session_data.get("duration_hours")
        if dur is not None:
            self._text(surf, f"{float(dur):.1f}h in bed", self._font(14), _WHITE,
                       center=(mid, 200))
            self._text(surf, self._times(), self._font(12), _MUTED, center=(mid, 222))

    def _render_morning_score(self):
        surf = self._surface
        d = self._session_data
        f_small = self._font(11)

        score = int(round(self._score))
        self._text(surf, str(score), self._font(72, bold=True, mono=True),
                   _score_color(score), center=(self.W // 2, 60))
        self._text(surf, "RECOVERY SCORE", f_small, _MUTED, center=(self.W // 2, 107))
        _pg.draw.line(surf, _BORDER, (20, 122), (220, 122), 1)

        self._text(surf, f"{float(d.get('duration_hours') or 0):.1f}h", self._font(14, mono=True),
                   _WHITE, topleft=(20, 130))
        self._text(surf, self._times(), self._font(12), _MUTED, topright=(220, 131))

        cards = [
            ("SLEEP STAGES", d.get("architecture_score"), _ARCH_CLR),
            ("CONTINUITY",   d.get("continuity_score"),   _CONT_CLR),
            ("BREATHING",    d.get("breathing_score"),    _BRTH_CLR),
            ("BEDROOM",      d.get("environment_score"),  _ENV_CLR),
        ]
        for i, (label, value, color) in enumerate(cards):
            x, y = 15 + 110 * (i % 2), 155 + 46 * (i // 2)
            self._rounded_rect(surf, _CARD_BG, _pg.Rect(x, y, 100, 40), radius=4)
            _pg.draw.rect(surf, color, _pg.Rect(x, y, 3, 40), border_radius=4)
            self._text(surf, label, self._font(9), _MUTED, topleft=(x + 8, y + 4))
            self._text(surf, "--" if value is None else str(int(round(value))),
                       self._font(18, mono=True), color, topleft=(x + 8, y + 15))

        y = 253
        for mark, factors, color in (("+", d.get("positive_factors"), _TEAL),
                                     ("-", d.get("negative_factors"), _RED)):
            if factors:
                line = self._wrap(f"{mark} {factors[0]}", f_small, self.W - 40, 1)[0]
                self._text(surf, line, f_small, color, topleft=(20, y))
                y += 17
        self._text(surf, "tap here for details", f_small, _MUTED, center=(self.W // 2, 306))

    # ── Layout: DETAILS ───────────────────────────────────────────────────────

    def show_details(self):
        """The factors behind the score in full. Any tap closes it."""
        self._current_layout = "details"
        if self._headless:
            return
        try:
            surf, font, y = self._surface, self._font(12), 14
            surf.fill(_BG)
            for title, factors, color in (
                    ("HELPED", self._session_data.get("positive_factors"), _TEAL),
                    ("HURT", self._session_data.get("negative_factors"), _RED)):
                self._text(surf, title, self._font(12, bold=True), color, topleft=(16, y))
                y += 20
                for factor in (factors or ["Nothing stood out"])[:3]:
                    for line in self._wrap(factor, font, self.W - 32, 2):
                        self._text(surf, line, font, _WHITE, topleft=(16, y))
                        y += 16
                    y += 5
                y += 6
            if config.APP_BASE_URL:
                self._text(surf, config.APP_BASE_URL.split("//")[-1], self._font(11), _MUTED,
                           center=(self.W // 2, 306))
            self._flush()
        except Exception as e:
            log.error("DETAILS render error: %s", e)

    # ── Touch / action ────────────────────────────────────────────────────────

    def simulate_touch(self, x: int, y: int):
        """Inject a synthetic touch at (x, y) in 240x320 space -- for tests and mock mode."""
        self._touch_queue.append((x, y))

    def simulate_action(self, action: str):
        """Inject an already resolved action, e.g. 'yes'."""
        self._pending_actions.append(action)

    def get_pending_action(self):
        """
        Return the next action, or None. Non-blocking.

        'yes' | 'not_yet' | 'dismiss' | 'log' : a button of the current layout
        'tap'     : a touch that hit no button, e.g. on a dark screen
        'timeout' : the bedtime prompt has been up for 5 minutes
        """
        if self._pending_actions:
            return self._pending_actions.pop(0)
        self._read_touches()
        if self._touch_queue:
            return self._resolve_touch(*self._touch_queue.pop(0))
        if self._pending_actions:
            return self._pending_actions.pop(0)
        if (self._current_layout == "bedtime_prompt"
                and self._prompt_start_time is not None
                and time.monotonic() - self._prompt_start_time >= self._BEDTIME_TIMEOUT_S):
            self._current_layout = None
            return "timeout"
        return None

    def _read_touches(self):
        """Move taps from the touch panel or the mock window into the queue."""
        if self._touch:
            try:
                point = self._touch.poll()
                if point:
                    self._touch_queue.append(point)
            except Exception as e:
                log.warning("Touch read error: %s", e)
        elif self._window and not self._headless:
            scale = config.SCREEN_MOCK_SCALE
            for event in _pg.event.get():
                if event.type == _pg.QUIT:
                    self._pending_actions.append("dismiss")
                elif event.type == _pg.MOUSEBUTTONDOWN:
                    self._touch_queue.append((event.pos[0] // scale, event.pos[1] // scale))

    def _resolve_touch(self, x: int, y: int):
        """Map a touch at (x, y) in 240x320 space to an action string."""
        if self._current_layout == "bedtime_prompt" and 20 <= x < 220:
            if 235 <= y < 300:
                return "yes"
            if 170 <= y < 220:
                return "not_yet"
        if self._current_layout == "morning":
            return "log" if y >= 245 and self._score is not None else "dismiss"
        if self._current_layout == "details":
            return "dismiss"
        return "tap"

    # ── Tick -- called every second by sleepmode.py ───────────────────────────

    def tick(self):
        """Redraw whatever changes by itself: clock, timeout bar, loading dots."""
        self._dot_idx = (self._dot_idx + 1) % 3
        if self._current_layout == "idle":
            self._render_idle()
        elif self._current_layout == "bedtime_prompt":
            self._render_bedtime_prompt()
        elif self._current_layout == "morning" and self._loading:
            self._render_morning()

    # ── Cleanup ───────────────────────────────────────────────────────────────

    def cleanup(self):
        """Turn off the backlight and release the hardware and pygame."""
        self.turn_off()
        for device in (self._panel, self._touch):
            if device:
                try:
                    device.close()
                except Exception as e:
                    log.debug("Cleanup error: %s", e)
        self._panel = self._touch = None
        if not self._headless:
            _pg.quit()
        self._fonts.clear()
        self._headless = True


# ── Auto-wake controller ──────────────────────────────────────────────────────

class AutoWake:
    """
    Manages screen backlight state based on presence events.

    States:
      SLEEP_ACTIVE  -- sleep session in progress; backlight forced off
      IDLE          -- no session; backlight off; tap-to-wake available
      AWAKE         -- backlight on; idle timer counting down to IDLE

    Transitions:
      bed_exit()    -- any state -> AWAKE (starts idle timer)
      sleep_start() -- any state -> SLEEP_ACTIVE
      tick()        -- AWAKE -> IDLE when idle_timeout_s elapses
    """

    SLEEP_ACTIVE = "sleep_active"
    IDLE         = "idle"
    AWAKE        = "awake"

    def __init__(self, screen: BasecampScreen, idle_timeout_s: int = None):
        self._screen  = screen
        self._timeout   = config.SCREEN_IDLE_TIMEOUT_S if idle_timeout_s is None else idle_timeout_s
        self._state     = self.IDLE
        self._wake_mono = None   # monotonic time when AWAKE state was entered

    @property
    def state(self) -> str:
        return self._state

    def bed_exit(self):
        self._state     = self.AWAKE
        self._wake_mono = time.monotonic()
        self._screen.turn_on()

    def sleep_start(self):
        self._state = self.SLEEP_ACTIVE
        self._screen.turn_off()

    def tap(self):
        if self._state != self.SLEEP_ACTIVE:
            self.bed_exit()

    def tick(self):
        if (self._state == self.AWAKE
                and self._wake_mono is not None
                and time.monotonic() - self._wake_mono >= self._timeout):
            self._state = self.IDLE
            self._screen.turn_off()


# ── Command line ──────────────────────────────────────────────────────────────

_DEMO_SESSION = {
    "score": 74,
    "duration_hours": 7.2,
    "bed_entry": "2026-06-09T22:00:00",
    "bed_exit": "2026-06-10T05:12:00",
    "architecture_score": 72,
    "continuity_score": 81,
    "breathing_score": 68,
    "environment_score": 79,
    "positive_factors": ["Fell asleep in 9 minutes", "No breathing pauses detected",
                         "Bedroom was comfortable at 19.1°C"],
    "negative_factors": ["CO2 peaked at 1380ppm at 4:10am (target: under 1000ppm)",
                         "REM sleep was low at an estimated 14% of sleep (target: 25%)"],
}


def run_demo(screen, seconds=4.0):
    """Cycle through all layouts until interrupted."""
    layouts = [
        ("IDLE", screen.show_idle),
        ("BEDTIME", screen.show_bedtime_prompt),
        ("LOADING", lambda: screen.show_morning({**_DEMO_SESSION, "score": None})),
        ("MORNING", lambda: screen.show_morning(_DEMO_SESSION)),
        ("DETAILS", screen.show_details),
    ]
    screen.turn_on()
    while True:
        for name, show in layouts:
            print(f"[DEMO] {name}")
            show()
            until = time.monotonic() + seconds
            while time.monotonic() < until:
                time.sleep(0.5)
                screen.tick()
                print_touches(screen)


def print_touches(screen):
    screen._read_touches()
    while screen._touch_queue:
        print("[TOUCH] x={} y={}".format(*screen._touch_queue.pop(0)))


def run_test(screen):
    """Wiring check: solid colours, a layout, then print touches until Ctrl-C."""
    if screen._panel is None:
        print("The display did not start; see the error above.")
        return
    screen.turn_on()
    for name, color in (("red", (255, 0, 0)), ("green", (0, 255, 0)), ("blue", (0, 0, 255))):
        print(f"The whole screen should be {name}")
        screen._surface.fill(color)
        screen._flush()
        time.sleep(1.5)
    screen.show_idle()
    print("The clock should be upright. Tap the corners: top left is about x=0 y=0, "
          "bottom right x=239 y=319.\nIf they are swapped or mirrored, set "
          "BASECAMP_TOUCH_SWAP_XY / _INVERT_X / _INVERT_Y. Ctrl-C to stop.")
    while True:
        print_touches(screen)
        time.sleep(0.02)


def main():
    parser = argparse.ArgumentParser(description="Basecamp screen controller")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true",
                      help="cycle through all layouts with made-up data")
    mode.add_argument("--test", action="store_true", help="check the wired panel on the Pi")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    screen = BasecampScreen(mock=config.MOCK_HARDWARE and not args.test)
    try:
        run_test(screen) if args.test else run_demo(screen)
    except KeyboardInterrupt:
        pass
    finally:
        screen.cleanup()


if __name__ == "__main__":
    main()
