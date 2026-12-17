#!/usr/bin/env python3
"""Hong Kong e-ink dashboard server for Kindle Paperwhite (portrait/landscape).

Fetches HKO weather, market indices and RTHK RSS, renders a grayscale PNG,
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
        # 簡短講法：淨係講今日晴天定落雨，唔要長文
        icon_labels = {
            50: "晴天", 51: "晴天", 52: "晴天",
            53: "有驟雨", 54: "有驟雨",
            60: "多雲", 61: "多雲", 62: "有雨", 63: "有雨",
            64: "大雨", 65: "雷暴", 70: "晴天", 71: "晴天",
            72: "晴天", 73: "晴天", 74: "晴天",
            75: "晴天", 76: "多雲", 77: "晴天",
            80: "大風", 81: "晴天", 82: "潮濕", 83: "有霧",
            84: "有霧", 85: "煙霞", 90: "炎熱", 91: "晴天",
            92: "清涼", 93: "寒冷",
        }
        return {
            "icon": icon_code,
            "condition": icon_labels.get(icon_code, ""),
            "temp": temp,
            "humidity": humidity,
            "rainfall": rainfall,
            "warnings": warnings,
        }

    try:
        return cached("weather", 600, load)
    except Exception as e:
        return {"icon": None, "condition": "", "temp": None,
                "humidity": None, "rainfall": None,
                "warnings": []}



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

def get_indices():
    def load():
        out=[]
        for cfg in CONFIG.get("indices",[]):
            entry={"label":cfg["label"],"price":None,"change":None,"pct":None,"time":""}
            try:
                url=f"https://query1.finance.yahoo.com/v8/finance/chart/{cfg['symbol']}?range=5d&interval=1d"
                req=urllib.request.Request(url,headers={"User-Agent":"Mozilla/5.0"})
                with urllib.request.urlopen(req,timeout=15) as r:
                    data=json.loads(r.read().decode("utf-8"))
                result=data["chart"]["result"][0]
                meta=result["meta"]
                closes=[c for c in result["indicators"]["quote"][0]["close"] if c is not None]
                price=meta.get("regularMarketPrice") or (closes[-1] if closes else None)
                prev=closes[-2] if len(closes)>=2 else None
                if price is not None and prev:
                    entry["price"]=price
                    entry["change"]=price-prev
                    entry["pct"]=(price-prev)/prev*100
                ts=meta.get("regularMarketTime")
                if ts:
                    entry["time"]=datetime.fromtimestamp(ts,HK).strftime("%m月%d日 %H:%M")
            except Exception:
                pass
            out.append(entry)
        return out
    try:
        return cached("indices",900,load)
    except Exception:
        return [{"label":c["label"],"price":None,"change":None,"pct":None,"time":""} for c in CONFIG.get("indices",[])]


# ---- Google Calendar 私密 iCal ----
# 私密地址只經環境變數 CALENDAR_ICS_URL 注入（GitHub Secret），
# 絕對唔好將地址寫入呢個檔案或者任何公開檔案。

def _ics_unescape(text):
    return (text.replace("\\n", "\n").replace("\\N", "\n")
            .replace("\\,", ",").replace("\\;", ";")
            .replace("\\\\", "\\").strip())


def _ics_parse_dt(value, params):
    """回傳 (datetime, all_day)。時間統一轉香港時間。"""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and value.isdigit()):
        dt = datetime.strptime(value, "%Y%m%d").replace(tzinfo=HK)
        return dt, True
    if value.endswith("Z"):
        dt = datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=timezone.utc)
        return dt.astimezone(HK), False
    dt = datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    tzid = params.get("TZID", "")
    if tzid and tzid != "Asia/Hong_Kong":
        try:
            from zoneinfo import ZoneInfo
            return dt.replace(tzinfo=ZoneInfo(tzid)).astimezone(HK), False
        except Exception:
            pass
    return dt.replace(tzinfo=HK), False


def _ics_expand(start, rrule, window_start, window_end):
    """展開 RRULE 每日/每週重複；唔支援嘅規則只回傳第一次。"""
    if not rrule:
        return [start] if window_start <= start < window_end else []
    rules = {}
    for part in rrule.split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            rules[k.strip().upper()] = v.strip()
    freq = rules.get("FREQ", "").upper()
    if freq not in ("DAILY", "WEEKLY"):
        return [start] if window_start <= start < window_end else []
    try:
        interval = max(1, int(rules.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    count = None
    if "COUNT" in rules:
        try:
            count = int(rules["COUNT"])
        except ValueError:
            count = None
    until = None
    if "UNTIL" in rules:
        try:
            until, _ = _ics_parse_dt(rules["UNTIL"], {})
            if len(rules["UNTIL"].strip()) == 8:
                until = until + timedelta(days=1) - timedelta(seconds=1)
        except Exception:
            until = None
    byday = None
    if freq == "WEEKLY" and "BYDAY" in rules:
        day_map = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
        byday = sorted({day_map[d] for d in rules["BYDAY"].split(",")
                        if d.strip().upper() in day_map})
        if not byday:
            byday = None
    out = []
    produced = 0
    step_days = interval if freq == "DAILY" else 7 * interval
    # 由開始日逐次推進；WEEKLY+BYDAY 就逐週展開指定星期
    if byday:
        week_start = start - timedelta(days=start.weekday())
        while True:
            done = False
            for wd in byday:
                occ = week_start + timedelta(days=wd)
                if occ < start:
                    continue
                if count is not None and produced >= count:
                    done = True
                    break
                if until is not None and occ > until:
                    done = True
                    break
                produced += 1
                if window_start <= occ < window_end:
                    out.append(occ)
                if occ >= window_end:
                    done = True
                    break
            if done or week_start >= window_end:
                break
            week_start += timedelta(days=step_days)
    else:
        occ = start
        while True:
            if count is not None and produced >= count:
                break
            if until is not None and occ > until:
                break
            if occ >= window_end and occ > start:
                break
            produced += 1
            if window_start <= occ < window_end:
                out.append(occ)
            occ = occ + timedelta(days=step_days)
            if produced > 1000:
                break
    return out


def parse_ics(text, now=None):
    """解析 ICS，回傳 [(開始時間, 全日, 標題)]，只包今日起 30 日內。"""
    now = now or datetime.now(HK)
    window_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    window_end = window_start + timedelta(days=30)
    # 摺行：以空白或 tab 開頭嘅行係上一行延續
    lines = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        elif raw.strip():
            lines.append(raw.rstrip())
    events = []
    current = None
    for line in lines:
        if line == "BEGIN:VEVENT":
            current = {}
        elif line == "END:VEVENT" and current is not None:
            events.append(current)
            current = None
        elif current is not None and ":" in line:
            left, value = line.split(":", 1)
            parts = left.split(";")
            name = parts[0].strip().upper()
            params = {}
            for part in parts[1:]:
                if "=" in part:
                    k, v = part.split("=", 1)
                    params[k.strip().upper()] = v.strip().strip('"')
            if name == "EXDATE":
                current.setdefault("EXDATE", []).append((value, params))
            else:
                current[name] = (value, params)
    out = []
    for ev in events:
        try:
            if "DTSTART" not in ev:
                continue
            start, all_day = _ics_parse_dt(*ev["DTSTART"])
            title = _ics_unescape(ev.get("SUMMARY", ("（無標題）", {}))[0]) or "（無標題）"
            rrule = ev.get("RRULE", (None, {}))[0]
            excluded = set()
            for value, params in ev.get("EXDATE", []):
                for piece in value.split(","):
                    try:
                        ex_dt, _ = _ics_parse_dt(piece, params)
                        excluded.add(ex_dt.date() if all_day else ex_dt)
                    except Exception:
                        pass
            for occ in _ics_expand(start, rrule, window_start, window_end):
                key = occ.date() if all_day else occ
                if key in excluded:
                    continue
                out.append((occ, all_day, title))
        except Exception:
            continue
    out.sort(key=lambda item: (item[0], not item[1], item[2]))
    return out


def get_calendar_items(now=None):
    """回傳 (事項文字列表, 錯誤提示)。冇設定/失敗時列表為 None。"""
    now = now or datetime.now(HK)
    url = os.environ.get("CALENDAR_ICS_URL", "").strip()
    if not url:
        return None, "行事曆未設定"
    try:
        text = fetch(url, timeout=20).decode("utf-8", "replace")
        events = parse_ics(text, now)
    except Exception:
        return None, "行事曆未設定"
    items = []
    for start, all_day, title in events[:3]:
        if start.date() == now.date():
            prefix = "全日" if all_day else start.strftime("%H:%M")
        else:
            prefix = start.strftime("%m/%d") + (" 全日" if all_day
                                               else start.strftime(" %H:%M"))
        items.append(f"{prefix} {title}")
    return items, None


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


def render_landscape():
    now=datetime.now(HK)
    weather=get_weather(); indices=get_indices(); news=get_news()
    width,height=1448,1072
    img=Image.new("L",(width,height),255); d=ImageDraw.Draw(img)
    margin=42; left_x=margin; left_w=640; right_x=730; right_w=width-right_x-margin
    weekdays=["星期一","星期二","星期三","星期四","星期五","星期六","星期日"]
    # 左上 日期
    d.text((left_x,30),now.strftime("%Y年%m月%d日"),font=font(54,True),fill=0)
    d.text((left_x,100),f"{weekdays[now.weekday()]}　{now.strftime('%H:%M')}",font=font(42,True),fill=0)
    d.line([(margin,168),(left_x+left_w,168)],fill=0,width=4)
    d.line([(706,190),(706,990)],fill=0,width=3)
    # 左中 天氣：簡單大字，淨係講晴天定落雨，唔要預報長文/展望/七天預測
    # 壓縮上移，俾位加高嘅行事曆卡（卡頂對齊右邊分隔線 y=452）
    y=188
    draw_weather_icon(d,left_x+10,y,150,weather.get("icon"))
    condition=weather.get("condition") or "天氣"
    d.text((left_x+200,y+6),condition,font=font(72,True),fill=0)
    temp=f"{weather['temp']}°C" if weather["temp"] is not None else "--°C"
    d.text((left_x+200,y+92),temp,font=font(84,True),fill=0)
    y=392
    if weather["warnings"]:
        warn_text="警告："+"、".join(weather["warnings"])
        d.rectangle([left_x,y,left_x+left_w,y+48],fill=0)
        d.text((left_x+18,y+7),warn_text,font=fit_font(d,warn_text,32,True,left_w-36),fill=255)
    else:
        sub=[CONFIG['weather_place']]
        if weather["humidity"] is not None: sub.append(f"濕度 {weather['humidity']}%")
        d.text((left_x+14,y+2),"　·　".join(sub),font=font(34),fill=0)
    # 左下 Google 行事曆：簡潔圓角卡片（完整標題；私密地址經 Secret 注入）
    # 卡頂 y=452 同右邊指數/新聞分隔線同一水平，卡高 560
    card=[left_x,452,left_x+left_w,1012]
    d.rounded_rectangle(card,radius=28,outline=0,width=3)
    pad=36
    # 大日期＋月份星期
    d.text((left_x+pad,482),str(now.day),font=font(120,True),fill=0)
    day_w=d.textlength(str(now.day),font=font(120,True))
    d.text((left_x+pad+day_w+28,512),f"{now.month}月",font=font(50,True),fill=0)
    d.text((left_x+pad+day_w+28,578),weekdays[now.weekday()],font=font(40),fill=0)
    d.text((left_x+left_w-pad-128,496),"行事曆",font=font(34,True),fill=0)
    d.line([(left_x+pad,652),(left_x+left_w-pad,652)],fill=0,width=2)
    cal_items, cal_error = get_calendar_items(now)
    y=692
    if cal_items is None:
        d.text((left_x+pad,y),cal_error,font=font(44,True),fill=0)
    elif not cal_items:
        d.text((left_x+pad,y),"今日冇事項",font=font(44,True),fill=0)
    else:
        for item in cal_items[:3]:
            draw_wrapped(d,left_x+pad,y,item,font(42),left_w-pad*2,50,max_lines=1)
            y+=84
    # 右上 指數
    y=24
    d.text((right_x,y),"股票指數",font=font(44,True),fill=0)
    d.text((right_x+430,y+12),"延遲報價",font=font(28),fill=0); y+=58
    for e in indices:
        d.text((right_x,y),e["label"],font=font(34,True),fill=0); y+=42
        if e["price"] is None:
            d.text((right_x+20,y),"指數資料暫時未能載入",font=font(32),fill=0)
        else:
            arrow="▲" if e["change"]>=0 else "▼"
            sign="+" if e["change"]>=0 else ""
            text=f"{e['price']:,.2f}　{arrow} {sign}{e['change']:,.2f} ({sign}{e['pct']:.2f}%)"
            d.text((right_x+20,y),text,font=fit_font(d,text,38,True,right_w-20),fill=0)
            if e["time"]:
                d.text((right_x+20,y+46),f"資料時間 {e['time']}（香港時間）",font=font(24),fill=0)
        y+=74
    # 右下 新聞，預留底部右下電量位
    y=470
    d.line([(right_x,y-18),(right_x+right_w,y-18)],fill=0,width=3)
    d.text((right_x,y),"重要新聞 · 港台",font=font(40,True),fill=0); y+=60
    for section in news:
        if y>935: break
        d.text((right_x,y),section["label"],font=font(32,True),fill=0); y+=42
        for title in section["titles"][:2]:
            if y>935: break
            y=draw_wrapped(d,right_x+20,y,"· "+title,font(28),right_w-20,34,max_lines=2); y+=6
        y+=8
    footer=f"輕按更新 · 長按左上角退出　更新 {now.strftime('%H:%M:%S')}"
    d.text((margin,height-52),footer,font=font(24),fill=0)
    buf=io.BytesIO(); img.save(buf,format="PNG",optimize=True); return buf.getvalue()


def render(orientation="landscape"):
    return render_landscape()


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
