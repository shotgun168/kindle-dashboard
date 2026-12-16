#!/usr/bin/env python3
"""Hong Kong e-ink dashboard server for Kindle Paperwhite (portrait/landscape).

Fetches HKO weather, Citybus ETA and RTHK RSS, renders a grayscale PNG,
Serves /dashboard.png (portrait) and /landscape.png for the KOReader plugin.
"""
import argparse
import io
import json
import os
import re
import socket
import sys
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

BASE = Path(__file__).resolve().parent
CONFIG = json.loads((BASE / "config.json").read_text(encoding="utf-8"))
HK = timezone(timedelta(hours=8))
W, H = 1072, 1448
CACHE = {}
STOP_CACHE_FILE = BASE / "bus_stop_cache.json"
UA = {"User-Agent": "KindleHKDashboard/1.0 (personal use)"}


def fetch(url, timeout=15):
    # 資料來源偶爾會中途斷線（例如 IncompleteRead），自動重試幾次先放棄。
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:
            last_error = e
            if attempt < 2:
                time.sleep(2)
    raise last_error


def fetch_json(url):
    return json.loads(fetch(url).decode("utf-8"))


def cached(key, ttl, fn):
    now = time.time()
    if key in CACHE and now - CACHE[key][0] < ttl:
        return CACHE[key][1]
    value = fn()
    CACHE[key] = (now, value)
    return value


def get_weather():
    def load():
        rhr = fetch_json(
            "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"
            "?dataType=rhrread&lang=tc"
        )
        flw = fetch_json(
            "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"
            "?dataType=flw&lang=tc"
        )
        warn = fetch_json(
            "https://data.weather.gov.hk/weatherAPI/opendata/weather.php"
            "?dataType=warnsum&lang=tc"
        )
        temp = None
        for item in rhr.get("temperature", {}).get("data", []):
            if item.get("place") == CONFIG["weather_place"]:
                temp = item.get("value")
        humidity = None
        hum_data = rhr.get("humidity", {}).get("data", [])
        if hum_data:
            humidity = hum_data[0].get("value")
        rainfall = None
        for item in rhr.get("rainfall", {}).get("data", []):
            if item.get("place") == CONFIG["rainfall_district"]:
                rainfall = item.get("max", item.get("value"))
        warnings = []
        if isinstance(warn, dict):
            for v in warn.values():
                if isinstance(v, dict) and v.get("name"):
                    warnings.append(v["name"])
        icon_list = rhr.get("icon") or []
        icon_code = icon_list[0] if icon_list else None
        icon_labels = {
            50: "陽光充沛", 51: "間有陽光", 52: "短暫陽光",
            53: "間有陽光，幾陣驟雨", 54: "短暫陽光，有驟雨",
            60: "多雲", 61: "密雲", 62: "微雨", 63: "雨",
            64: "大雨", 65: "雷暴", 70: "天色良好", 71: "天色良好",
            72: "天色良好", 73: "天色良好", 74: "天色良好",
            75: "天色良好", 76: "多雲", 77: "天色良好",
            80: "大風", 81: "乾燥", 82: "潮濕", 83: "霧",
            84: "薄霧", 85: "煙霞", 90: "熱", 91: "暖",
            92: "涼", 93: "冷",
        }
        return {
            "icon": icon_code,
            "condition": icon_labels.get(icon_code, ""),
            "temp": temp,
            "humidity": humidity,
            "rainfall": rainfall,
            "warnings": warnings,
            "forecast": (flw.get("forecastDesc") or "").strip(),
            "outlook": (flw.get("outlook") or "").strip(),
        }

    try:
        return cached("weather", 600, load)
    except Exception as e:
        return {"icon": None, "condition": "", "temp": None,
                "humidity": None, "rainfall": None,
                "warnings": [], "forecast": "天氣資料暫時未能載入，稍後會自動再試",
                "outlook": ""}


def resolve_stop_id(route_cfg):
    cache = {}
    if STOP_CACHE_FILE.exists():
        try:
            cache = json.loads(STOP_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    key = route_cfg["route"]
    if key in cache:
        return cache[key]

    route = route_cfg["route"]
    direction = route_cfg.get("direction", "outbound")
    data = fetch_json(
        f"https://rt.data.gov.hk/v2/transport/citybus/route-stop/CTB/{route}/{direction}"
    ).get("data", [])

    def stop_name(stop_id):
        info = fetch_json(
            f"https://rt.data.gov.hk/v2/transport/citybus/stop/{stop_id}"
        ).get("data", {})
        return info.get("name_tc", "")

    chosen = None
    seq = route_cfg.get("stop_seq")
    for item in data:
        if seq and item.get("seq") == seq:
            if CONFIG["bus_stop_name"] in stop_name(item["stop"]):
                chosen = item["stop"]
            break
    if not chosen:
        for item in data:
            if CONFIG["bus_stop_name"] in stop_name(item["stop"]):
                chosen = item["stop"]
                break
    if not chosen:
        raise RuntimeError(f"找不到 {route} 嘅{CONFIG['bus_stop_name']}站")
    cache[key] = chosen
    STOP_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=2),
                               encoding="utf-8")
    return chosen


def get_bus():
    now = datetime.now(HK)
    results = []
    for cfg in CONFIG["bus_routes"]:
        entry = {"route": cfg["route"], "destination": cfg["destination"],
                 "etas": [], "note": ""}
        try:
            stop_id = resolve_stop_id(cfg)
            data = fetch_json(
                f"https://rt.data.gov.hk/v2/transport/citybus/eta/CTB/{stop_id}/{cfg['route']}"
            ).get("data", [])
            for item in data:
                if item.get("dir") not in (None, "O"):
                    continue
                eta_raw = item.get("eta")
                if not eta_raw:
                    continue
                eta = datetime.fromisoformat(eta_raw)
                minutes = max(0, round((eta - now).total_seconds() / 60))
                entry["etas"].append({
                    "minutes": minutes,
                    "time": eta.strftime("%H:%M"),
                    "remark": (item.get("rmk_tc") or "").strip(),
                })
            entry["etas"] = entry["etas"][:3]
            if not entry["etas"]:
                entry["note"] = "暫無到站預報（可能未到服務時間）"
        except Exception as e:
            entry["note"] = "資料暫時未能載入，稍後會自動再試"
        results.append(entry)
    return results


def get_news():
    def load():
        sections = []
        for feed in CONFIG["news_feeds"]:
            titles = []
            try:
                root = ET.fromstring(fetch(feed["url"]))
                for item in root.iter("item"):
                    title = item.findtext("title", "").strip()
                    title = re.sub(r"\s+", " ", title)
                    if title:
                        titles.append(title)
                    if len(titles) >= max(feed.get("count", 2), 3):
                        break
            except Exception as e:
                titles = ["新聞暫時未能載入，稍後會自動再試"]
            sections.append({"label": feed["label"], "titles": titles})
        return sections

    return cached("news", 600, load)


def font(size, bold=False):
    candidates = [
        str(BASE / "fonts" / ("msjhbd.ttc" if bold else "msjh.ttc")),
        str(BASE / "fonts" / "NotoSansCJKtc-Bold.otf") if bold
        else str(BASE / "fonts" / "NotoSansCJKtc-Regular.otf"),
        r"C:\Windows\Fonts\msjhbd.ttc" if bold else r"C:\Windows\Fonts\msjh.ttc",
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold
        else "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                pass
    return ImageFont.load_default()


def wrap(draw, text, fnt, max_width, max_lines=None):
    lines, current = [], ""
    for ch in text:
        trial = current + ch
        if draw.textlength(trial, font=fnt) <= max_width:
            current = trial
        else:
            if current:
                lines.append(current)
            current = ch
            if max_lines and len(lines) >= max_lines:
                break
    if current and (not max_lines or len(lines) < max_lines):
        lines.append(current)
    if max_lines and len(lines) > max_lines:
        lines = lines[:max_lines]
    if max_lines and len(lines) == max_lines and len("".join(lines)) < len(text):
        lines[-1] = lines[-1][:-1] + "…"
    return lines


def fit_font(draw, text, size, bold, max_width, min_size=24):
    """Shrink the font until the text fits max_width (e.g. three bus ETAs)."""
    while size > min_size and draw.textlength(text, font=font(size, bold)) > max_width:
        size -= 1
    return font(size, bold)


def draw_wrapped(draw, x, y, text, fnt, max_width, line_height, max_lines=None):
    for line in wrap(draw, text, fnt, max_width, max_lines):
        draw.text((x, y), line, font=fnt, fill=0)
        y += line_height
    return y



def _draw_sun(d, cx, cy, r):
    import math
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=6)
    for i in range(8):
        a = math.pi * i / 4
        x1, y1 = cx + math.cos(a) * (r + 8), cy + math.sin(a) * (r + 8)
        x2, y2 = cx + math.cos(a) * (r + 24), cy + math.sin(a) * (r + 24)
        d.line([(x1, y1), (x2, y2)], fill=0, width=6)


def _draw_cloud(d, x, y, w):
    h = w * 0.52
    d.arc([x, y + h * 0.25, x + w * 0.55, y + h * 1.15], 90, 270, fill=0, width=6)
    d.arc([x + w * 0.22, y, x + w * 0.78, y + h], 180, 360, fill=0, width=6)
    d.arc([x + w * 0.52, y + h * 0.2, x + w, y + h * 1.1], 270, 90, fill=0, width=6)
    d.line([(x + w * 0.16, y + h * 0.92), (x + w * 0.88, y + h * 0.92)],
           fill=0, width=6)


def _draw_rain(d, x, y, count):
    for i in range(count):
        rx = x + i * 30
        d.line([(rx, y), (rx - 10, y + 30)], fill=0, width=6)


def draw_weather_icon(d, x, y, size, code):
    """Draw a simple e-ink friendly weather icon for an HKO icon code."""
    code = code or 60
    if code == 50:
        _draw_sun(d, x + size / 2, y + size / 2, size * 0.26)
    elif code in (51, 52):
        _draw_sun(d, x + size * 0.34, y + size * 0.34, size * 0.17)
        _draw_cloud(d, x + size * 0.18, y + size * 0.42, size * 0.78)
    elif code in (53, 54):
        _draw_sun(d, x + size * 0.32, y + size * 0.3, size * 0.15)
        _draw_cloud(d, x + size * 0.16, y + size * 0.36, size * 0.8)
        _draw_rain(d, x + size * 0.34, y + size * 0.82, 3)
    elif code == 61:
        _draw_cloud(d, x + size * 0.05, y + size * 0.12, size * 0.72)
        _draw_cloud(d, x + size * 0.24, y + size * 0.42, size * 0.74)
    elif code in (62, 63, 64):
        _draw_cloud(d, x + size * 0.08, y + size * 0.1, size * 0.84)
        _draw_rain(d, x + size * 0.28, y + size * 0.68,
                   {62: 2, 63: 3, 64: 4}[code])
    elif code == 65:
        _draw_cloud(d, x + size * 0.08, y + size * 0.08, size * 0.84)
        bx, by = x + size * 0.52, y + size * 0.62
        d.polygon([(bx, by), (bx - 22, by + 42), (bx + 2, by + 42),
                   (bx - 14, by + 78), (bx + 28, by + 30), (bx + 4, by + 30)],
                  fill=0)
    elif code in (83, 84, 85):
        _draw_cloud(d, x + size * 0.1, y + size * 0.05, size * 0.8)
        for i in range(3):
            ly = y + size * (0.66 + i * 0.13)
            d.line([(x + size * 0.18, ly), (x + size * 0.86, ly)],
                   fill=0, width=6)
    elif code == 80:
        for i, ly in enumerate((0.3, 0.5, 0.7)):
            yy = y + size * ly
            d.line([(x + size * 0.12, yy), (x + size * (0.72 - i * 0.1), yy)],
                   fill=0, width=6)
            d.arc([x + size * (0.58 - i * 0.1), yy - 18,
                   x + size * (0.86 - i * 0.1), yy + 18], 270, 90, fill=0, width=6)
    elif 70 <= code <= 77:
        # Fine weather / night: crescent moon with a star
        d.arc([x + size * 0.2, y + size * 0.14, x + size * 0.78, y + size * 0.86],
              100, 260, fill=0, width=7)
        d.arc([x + size * 0.38, y + size * 0.2, x + size * 0.86, y + size * 0.8],
              100, 260, fill=0, width=7)
        sx, sy = x + size * 0.78, y + size * 0.24
        d.line([(sx - 14, sy), (sx + 14, sy)], fill=0, width=5)
        d.line([(sx, sy - 14), (sx, sy + 14)], fill=0, width=5)
    else:
        _draw_cloud(d, x + size * 0.08, y + size * 0.22, size * 0.84)


def render_portrait():
    now = datetime.now(HK)
    weather = get_weather()
    bus = get_bus()
    news = get_news()

    img = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(img)
    margin = 48
    inner = W - margin * 2

    # Header
    d.text((margin, 34), "調景嶺資訊屏", font=font(54, True), fill=0)
    d.text((margin, 104), now.strftime("%Y年%m月%d日  %H:%M"),
           font=font(40), fill=0)
    d.line([(margin, 168), (W - margin, 168)], fill=0, width=4)

    # Weather
    y = 192
    d.text((margin, y),
           f"天氣 · {CONFIG['weather_place']}" +
           (f" · {weather['condition']}" if weather.get("condition") else ""),
           font=font(42, True), fill=0)
    y += 64
    temp = f"{weather['temp']}°C" if weather["temp"] is not None else "--°C"
    draw_weather_icon(d, margin, y - 6, 128, weather.get("icon"))
    d.text((margin + 148, y), temp, font=font(84, True), fill=0)
    details = []
    if weather["humidity"] is not None:
        details.append(f"濕度 {weather['humidity']}%")
    if weather["rainfall"] is not None:
        details.append(f"{CONFIG['rainfall_district']}雨量 {weather['rainfall']} 毫米")
    d.text((margin + 470, y + 18), "\n".join(details), font=font(34), fill=0,
           spacing=12)
    y += 108
    if weather["warnings"]:
        d.rectangle([margin, y, W - margin, y + 58], fill=0)
        d.text((margin + 18, y + 8), "警告：" + "、".join(weather["warnings"]),
               font=font(34, True), fill=255)
        y += 74
    y = draw_wrapped(d, margin, y, weather["forecast"], font(32), inner, 42,
                     max_lines=2)
    if weather["outlook"] and not weather["warnings"]:
        y = draw_wrapped(d, margin, y + 4, "展望：" + weather["outlook"],
                         font(30), inner, 40, max_lines=1)

    y += 14
    d.line([(margin, y), (W - margin, y)], fill=0, width=3)
    y += 24

    # Bus
    d.text((margin, y), f"巴士 · {CONFIG['bus_stop_name']}",
           font=font(42, True), fill=0)
    y += 68
    for entry in bus:
        d.text((margin, y), entry["route"], font=font(48, True), fill=0)
        d.text((margin + 190, y + 8), f"往{entry['destination']}",
               font=font(36), fill=0)
        y += 60
        if entry["etas"]:
            parts = []
            for eta in entry["etas"]:
                label = "即將到站" if eta["minutes"] == 0 else f"{eta['minutes']} 分鐘"
                parts.append(f"{label}（{eta['time']}）")
            remarks = sorted({e["remark"] for e in entry["etas"] if e["remark"]})
            text = "　".join(parts)
            if remarks:
                text += f"（{remarks[0][:8]}）"
            d.text((margin + 24, y), text,
                   font=fit_font(d, text, 36, True, inner - 24), fill=0)
        else:
            d.text((margin + 24, y), entry["note"], font=font(32), fill=0)
        y += 46

    d.line([(margin, y), (W - margin, y)], fill=0, width=3)
    y += 24

    # News
    d.text((margin, y), "港台新聞", font=font(42, True), fill=0)
    y += 64
    for section in news:
        d.text((margin, y), section["label"], font=font(34, True), fill=0)
        y += 44
        for title in section["titles"][:2]:
            y = draw_wrapped(d, margin + 24, y, "· " + title, font(29),
                             inner - 24, 35, max_lines=2)
            y += 6
        y += 10
        if y > H - 150:
            break

    footer = f"輕按更新 · 長按左上角退出　資料：香港天文台、城巴、香港電台　更新 {now.strftime('%H:%M:%S')}"
    d.text((margin, H - 58), footer,
           font=fit_font(d, footer, 24, False, W - 2 * margin, min_size=18), fill=0)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render_landscape():
    now = datetime.now(HK)
    weather = get_weather()
    bus = get_bus()
    news = get_news()
    width, height = 1448, 1072
    img = Image.new("L", (width, height), 255)
    d = ImageDraw.Draw(img)
    margin = 42
    left_x = margin
    left_w = 760
    right_x = 850
    right_w = width - right_x - margin

    d.text((left_x, 28), "調景嶺資訊屏", font=font(50, True), fill=0)
    d.text((left_x + 390, 42), now.strftime("%m月%d日 %H:%M"),
           font=font(38), fill=0)
    d.line([(margin, 104), (width - margin, 104)], fill=0, width=4)
    d.line([(822, 128), (822, height - 70)], fill=0, width=3)

    y = 128
    d.text((left_x, y),
           f"天氣 · {CONFIG['weather_place']}" +
           (f" · {weather['condition']}" if weather.get("condition") else ""),
           font=font(40, True), fill=0)
    y += 58
    temp = f"{weather['temp']}°C" if weather["temp"] is not None else "--°C"
    draw_weather_icon(d, left_x, y - 6, 124, weather.get("icon"))
    d.text((left_x + 144, y), temp, font=font(82, True), fill=0)
    details = []
    if weather["humidity"] is not None:
        details.append(f"濕度 {weather['humidity']}%")
    if weather["rainfall"] is not None:
        details.append(f"{CONFIG['rainfall_district']}雨量 {weather['rainfall']} 毫米")
    d.text((left_x + 440, y + 14), "\n".join(details), font=font(33),
           fill=0, spacing=12)
    y += 108
    if weather["warnings"]:
        d.rectangle([left_x, y, left_x + left_w, y + 54], fill=0)
        d.text((left_x + 16, y + 7),
               "警告：" + "、".join(weather["warnings"]),
               font=font(32, True), fill=255)
        y += 68
    y = draw_wrapped(d, left_x, y, weather["forecast"], font(31), left_w,
                     40, max_lines=2)
    y += 16
    d.line([(left_x, y), (left_x + left_w, y)], fill=0, width=3)
    y += 20
    d.text((left_x, y), f"巴士 · {CONFIG['bus_stop_name']}",
           font=font(40, True), fill=0)
    y += 62
    for entry in bus:
        d.text((left_x, y), entry["route"], font=font(48, True), fill=0)
        d.text((left_x + 190, y + 8), f"往{entry['destination']}",
               font=font(35), fill=0)
        y += 60
        if entry["etas"]:
            parts = []
            for eta in entry["etas"]:
                label = "即將到站" if eta["minutes"] == 0 else f"{eta['minutes']} 分鐘"
                parts.append(f"{label}（{eta['time']}）")
            remarks = sorted({e["remark"] for e in entry["etas"] if e["remark"]})
            text = "　".join(parts)
            if remarks:
                text += f"（{remarks[0][:8]}）"
            d.text((left_x + 24, y), text,
                   font=fit_font(d, text, 35, True, left_w - 24), fill=0)
        else:
            d.text((left_x + 24, y), entry["note"], font=font(31), fill=0)
        y += 58
    if weather["outlook"]:
        y += 8
        draw_wrapped(d, left_x, y, "展望：" + weather["outlook"], font(29),
                     left_w, 38, max_lines=2)

    y = 128
    d.text((right_x, y), "港台新聞", font=font(40, True), fill=0)
    y += 62
    for index, section in enumerate(news):
        d.text((right_x, y), section["label"], font=font(34, True), fill=0)
        y += 46
        count = 2 if index == 2 else 3
        for title in section["titles"][:count]:
            y = draw_wrapped(d, right_x + 20, y, "· " + title, font(29),
                             right_w - 20, 36, max_lines=2)
            y += 8
        y += 12
        if y > height - 120:
            break

    footer = f"輕按更新 · 長按左上角退出　資料：香港天文台、城巴、香港電台　更新 {now.strftime('%H:%M:%S')}"
    d.text((margin, height - 52), footer,
           font=fit_font(d, footer, 24, False, width - 2 * margin, min_size=18), fill=0)
    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def render(orientation="portrait"):
    if orientation == "landscape":
        return render_landscape()
    return render_portrait()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/dashboard.png") or self.path.startswith("/landscape.png"):
            try:
                orientation = "landscape" if self.path.startswith("/landscape.png") else "portrait"
                data = render(orientation)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(data)
            except Exception as e:
                self.send_error(500, str(e))
        elif self.path == "/":
            body = "Kindle HK Dashboard server is running. Open /dashboard.png or /landscape.png".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def log_message(self, fmt, *args):
        print(f"[{datetime.now(HK).strftime('%H:%M:%S')}] {fmt % args}")


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", metavar="PATH",
                        help="render one PNG to PATH and exit")
    parser.add_argument("--landscape", action="store_true",
                        help="render landscape instead of portrait")
    args = parser.parse_args()
    if args.once:
        Path(args.once).write_bytes(render("landscape" if args.landscape else "portrait"))
        print(f"Wrote {args.once}")
        return
    port = CONFIG.get("port", 8787)
    print("Kindle 香港資訊屏伺服器已啟動")
    print(f"請將 Kindle 插件 SERVER_BASE 改為：http://{lan_ip()}:{port}")
    print("按 Ctrl+C 停止")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
