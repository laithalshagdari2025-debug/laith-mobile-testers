#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
مختبر ليث للجوال | Laith Mobile Testers
أداة أصلية مجانية بالكامل لاختبار تطبيقات أندرويد على محاكيات
GitHub Actions (مجانية للمستودعات العامة) أو أي جهاز/محاكٍ موصول بـ adb.

بدون أي نموذج مدفوع: قواعد + فحص شجرة الواجهة (uiautomator) +
تحليل لقطات + سجلات الأعطال. نموذج مجاني اختياري بمفتاحك إن أردت
(متغيرات البيئة AI_BASE_URL / AI_API_KEY / AI_MODEL) لتلخيص التقرير فقط.
"""
import argparse, base64, hashlib, html, json, os, re, struct, subprocess
import sys, time, urllib.request, xml.etree.ElementTree as ET, zlib
from pathlib import Path

# ---------------------------------------------------------------- تطبيع عربي
_AR = str.maketrans({
    "إ": "ا", "أ": "ا", "آ": "ا", "ٱ": "ا", "ة": "ه", "ى": "ي",
    "ؤ": "و", "ئ": "ي", "ـ": "", "ٰ": "",
})
_DIACRITICS = re.compile(r"[ً-ٰٟ]")

def normalize(text):
    """بحث يتجاهل الهمزات والتاء المربوطة والتشكيل والأرقام العربية."""
    if not text:
        return ""
    text = _DIACRITICS.sub("", str(text)).translate(_AR)
    text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    return re.sub(r"\s+", " ", text).strip().lower()

# ---------------------------------------------------------------- قراءة PNG
def png_stats(data):
    """إحصاءات لقطة PNG بمكتبة بايثون القياسية فقط (بدون Pillow)."""
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, w, h, depth, color = 8, b"", 0, 0, 8, 2
    while pos < len(data):
        size = struct.unpack(">I", data[pos:pos + 4])[0]
        kind = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + size]
        if kind == b"IHDR":
            w, h, depth, color = struct.unpack(">IIBB", chunk[:10])
        elif kind == b"IDAT":
            idat += chunk
        pos += 12 + size
    if not w or depth != 8:
        return {"width": w, "height": h}
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}.get(color, 3)
    raw = zlib.decompress(idat)
    stride = w * channels
    prev = bytearray(stride)
    total = dark = bright = samples = 0
    colors = set()
    off = 0
    step = max(1, h // 120)  # عيّنة صفوف لتسريع التحليل
    for y in range(h):
        f = raw[off]; line = bytearray(raw[off + 1:off + 1 + stride]); off += 1 + stride
        if f == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 255
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif f == 3:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        prev = line
        if y % step:
            continue
        for x in range(0, stride, channels * max(1, w // 90)):
            px = line[x:x + channels]
            lum = sum(px[:3]) / max(1, min(3, channels))
            total += lum; samples += 1
            if lum < 18: dark += 1
            if lum > 240: bright += 1
            colors.add(bytes(px[:3]))
    if not samples:
        return {"width": w, "height": h}
    return {"width": w, "height": h, "mean": round(total / samples, 1),
            "dark_ratio": round(dark / samples, 3),
            "bright_ratio": round(bright / samples, 3),
            "unique_colors": len(colors)}

def is_black_screen(stats):
    return bool(stats) and stats.get("dark_ratio", 0) > 0.97 and stats.get("unique_colors", 99) < 12

def is_blank_screen(stats):
    return bool(stats) and stats.get("bright_ratio", 0) > 0.995 and stats.get("unique_colors", 99) <= 3

# ---------------------------------------------------------------- شجرة الواجهة
class Node:
    __slots__ = ("text", "desc", "rid", "cls", "bounds", "clickable", "enabled", "package")
    def __init__(self, el):
        a = el.attrib
        self.text = a.get("text", ""); self.desc = a.get("content-desc", "")
        self.rid = a.get("resource-id", ""); self.cls = a.get("class", "")
        self.clickable = a.get("clickable") == "true"
        self.enabled = a.get("enabled") != "false"
        self.package = a.get("package", "")
        m = re.findall(r"-?\d+", a.get("bounds", ""))
        self.bounds = tuple(map(int, m[:4])) if len(m) == 4 else (0, 0, 0, 0)
    @property
    def center(self):
        x1, y1, x2, y2 = self.bounds
        return ((x1 + x2) // 2, (y1 + y2) // 2)
    @property
    def label(self):
        return self.text or self.desc or self.rid.rsplit("/", 1)[-1]
    def visible(self):
        x1, y1, x2, y2 = self.bounds
        return x2 > x1 and y2 > y1

def parse_hierarchy(xml_text):
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    return [Node(el) for el in root.iter("node")]

def hierarchy_hash(nodes):
    sig = "|".join(f"{n.label}:{n.bounds}:{n.clickable}" for n in nodes if n.visible())
    return hashlib.sha1(sig.encode()).hexdigest()[:16]

def find(nodes, query):
    """بحث بالنص أو الوصف أو المعرّف، مع تطبيع عربي."""
    q = normalize(query)
    exact, partial = [], []
    for n in nodes:
        if not n.visible():
            continue
        for field in (n.text, n.desc, n.rid, n.rid.rsplit("/", 1)[-1]):
            nf = normalize(field)
            if nf == q and q:
                exact.append(n); break
            if q and q in nf:
                partial.append(n); break
    pool = exact or partial
    if not pool:
        return None
    # فضّل القابل للنقر، ثم الأصغر مساحة (الأدق)
    pool.sort(key=lambda n: (not n.clickable,
                             (n.bounds[2] - n.bounds[0]) * (n.bounds[3] - n.bounds[1])))
    return pool[0]

def clickable_nodes(nodes, package=None):
    seen, out = set(), []
    for n in nodes:
        if not n.clickable or not n.enabled or not n.visible():
            continue
        if package and n.package and n.package != package:
            continue
        key = (normalize(n.label), n.bounds)
        if key in seen:
            continue
        seen.add(key); out.append(n)
    return out

# ---------------------------------------------------------------- adb
class Adb:
    def __init__(self, serial=None, adb="adb"):
        self.adb, self.serial = adb, serial
    def run(self, *args, timeout=60, binary=False):
        cmd = [self.adb] + (["-s", self.serial] if self.serial else []) + list(args)
        try:
            p = subprocess.run(cmd, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return 1, b"" if binary else f"adb error: {e}"
        return p.returncode, p.stdout if binary else p.stdout.decode("utf-8", "replace")
    def shell(self, *args, **kw):
        return self.run("shell", *args, **kw)
    def wait_boot(self, timeout=180):
        end = time.time() + timeout
        while time.time() < end:
            _, out = self.shell("getprop", "sys.boot_completed", timeout=15)
            if out.strip() == "1":
                return True
            time.sleep(3)
        return False
    def install(self, apk):
        code, out = self.run("install", "-r", "-t", str(apk), timeout=300)
        return code == 0 and "Success" in out, out.strip()[-400:]
    def launch(self, package):
        return self.shell("monkey", "-p", package, "-c",
                          "android.intent.category.LAUNCHER", "1", timeout=60)
    def pid(self, package):
        _, out = self.shell("pidof", package, timeout=15)
        return out.strip().split()[0] if out.strip() else None
    def hierarchy(self):
        self.shell("uiautomator", "dump", "/sdcard/laith_dump.xml", timeout=30)
        _, out = self.run("exec-out", "cat", "/sdcard/laith_dump.xml", timeout=30)
        return out
    def screenshot(self):
        _, data = self.run("exec-out", "screencap", "-p", timeout=30, binary=True)
        return data
    def tap(self, x, y):
        return self.shell("input", "tap", str(x), str(y), timeout=20)
    def swipe(self, x1, y1, x2, y2, ms=350):
        return self.shell("input", "swipe", str(x1), str(y1), str(x2), str(y2), str(ms), timeout=20)
    def text(self, s):
        # إدخال عربي: بث عبر الحافظة إن توفر، وإلا input text مع ترميز
        self.shell("cmd", "clipboard", "set", "--user", "0", s, timeout=15)
        code, _ = self.shell("input", "keyevent", "279", timeout=15)  # KEYCODE_PASTE
        if code != 0:
            self.shell("input", "text", s.replace(" ", "%s"), timeout=20)
    def key(self, name):
        codes = {"back": 4, "home": 3, "enter": 66, "menu": 82}
        return self.shell("input", "keyevent", str(codes.get(name, name)), timeout=15)
    def logcat_crashes(self, package, since_lines=4000):
        _, out = self.run("logcat", "-d", "-t", str(since_lines), timeout=30)
        hits = []
        for line in out.splitlines():
            if ("FATAL EXCEPTION" in line or "ANR in" in line or
                    ("Process" in line and package in line and "died" in line)):
                hits.append(line.strip()[:300])
        return hits
    def clear_logcat(self):
        self.run("logcat", "-c", timeout=15)
    def set_locale_arabic(self):
        self.shell("setprop", "persist.sys.locale", "ar-EG", timeout=15)
        self.shell("settings", "put", "system", "system_locales", "ar-EG", timeout=15)
    def screen_size(self):
        _, out = self.shell("wm", "size", timeout=15)
        m = re.search(r"(\d+)x(\d+)", out)
        return (int(m.group(1)), int(m.group(2))) if m else (1080, 1920)

# ---------------------------------------------------------------- المشغّل
class Tester:
    def __init__(self, adb, package, outdir, settle=1.2):
        self.adb, self.package, self.settle = adb, package, settle
        self.out = Path(outdir); (self.out / "screenshots").mkdir(parents=True, exist_ok=True)
        self.steps, self.bugs, self.shot_no = [], [], 0
        self.nodes, self.last_hash = [], ""
    def refresh(self):
        xml = self.adb.hierarchy()
        self.nodes = parse_hierarchy(xml)
        self.last_hash = hierarchy_hash(self.nodes)
        return self.nodes
    def shot(self, name):
        data = self.adb.screenshot()
        self.shot_no += 1
        fname = f"{self.shot_no:02d}-{re.sub(r'[^A-Za-z0-9_-]+','-',name)}.png"
        (self.out / "screenshots" / fname).write_bytes(data)
        return fname, png_stats(data)
    def record(self, action, ok, detail="", shot=None):
        self.steps.append({"action": action, "ok": bool(ok), "detail": detail, "shot": shot})
        mark = "✓" if ok else "✗"
        print(f"[{mark}] {action} {detail}".rstrip())
        return ok
    def bug(self, kind, detail, shot=None):
        self.bugs.append({"kind": kind, "detail": detail, "shot": shot})
        print(f"  🐞 {kind}: {detail}")
    def check_health(self, where):
        """كشف: انهيار، شاشة سوداء/فارغة، تجميد (حوار ANR)، خروج العملية."""
        fname, stats = self.shot(where)
        if is_black_screen(stats):
            self.bug("شاشة سوداء", f"عند «{where}» متوسط إضاءة {stats.get('mean')}", fname)
        elif is_blank_screen(stats):
            self.bug("شاشة فارغة", f"عند «{where}»", fname)
        anr = find(self.nodes, "isn't responding") or find(self.nodes, "لا يستجيب")
        if anr:
            self.bug("تجميد ANR", f"حوار عدم الاستجابة ظاهر عند «{where}»", fname)
        if self.package and not self.adb.pid(self.package):
            self.bug("انهيار/خروج", f"عملية {self.package} غير حية عند «{where}»", fname)
        for hit in self.adb.logcat_crashes(self.package or ""):
            if hit not in [b["detail"] for b in self.bugs]:
                self.bug("سجل انهيار", hit, fname)
        return fname, stats
    # ---------------------------------------------------------- خطوات سيناريو
    def step(self, spec):
        action = spec.get("action", "")
        wait = float(spec.get("wait", self.settle))
        if action == "wait":
            time.sleep(float(spec.get("seconds", 2)))
            self.refresh(); return self.record("انتظار", True)
        if action == "launch":
            self.adb.launch(self.package); time.sleep(wait + 1)
            self.refresh(); self.check_health("بعد الفتح")
            return self.record("فتح التطبيق", bool(self.nodes))
        if action in ("tap", "assert_text", "assert_not_text", "wait_text"):
            target = spec.get("text") or spec.get("target", "")
            deadline = time.time() + float(spec.get("timeout", 10 if action == "wait_text" else 4))
            node = None
            while time.time() < deadline:
                self.refresh()
                node = find(self.nodes, target)
                if node or action == "assert_not_text":
                    break
                time.sleep(0.6)
            if action == "assert_not_text":
                return self.record(f"غياب «{target}»", node is None)
            if not node:
                fname, _ = self.shot("not-found")
                self.bug("عنصر مفقود", f"لم يُوجد «{target}»", fname)
                return self.record(f"{action} «{target}»", False, "غير موجود", fname)
            if action != "tap":
                return self.record(f"وجود «{target}»", True)
            before = self.last_hash
            x, y = node.center
            self.adb.tap(x, y); time.sleep(wait); self.refresh()
            changed = self.last_hash != before
            if not changed and spec.get("expect_change", True):
                fname, _ = self.shot("dead-button")
                self.bug("زر ميت محتمل", f"نقر «{target}» لم يغيّر الواجهة", fname)
                return self.record(f"نقر «{target}»", False, "لا تغيير", fname)
            self.check_health(f"بعد نقر {target}")
            return self.record(f"نقر «{target}»", True)
        if action == "type":
            self.adb.text(spec.get("text", "")); time.sleep(wait); self.refresh()
            return self.record("كتابة نص", True, spec.get("text", "")[:40])
        if action == "swipe":
            w, h = self.adb.screen_size()
            d = spec.get("direction", "up")
            pts = {"up": (w//2, int(h*.75), w//2, int(h*.3)),
                   "down": (w//2, int(h*.3), w//2, int(h*.75)),
                   "left": (int(w*.8), h//2, int(w*.2), h//2),
                   "right": (int(w*.2), h//2, int(w*.8), h//2)}[d]
            self.adb.swipe(*pts); time.sleep(wait); self.refresh()
            return self.record(f"تمرير {d}", True)
        if action == "back":
            self.adb.key("back"); time.sleep(wait); self.refresh()
            return self.record("رجوع", True)
        if action == "screenshot":
            fname, stats = self.check_health(spec.get("name", "لقطة"))
            return self.record("لقطة وفحص صحة", not is_black_screen(stats), "", fname)
        if action == "explore":
            return self.explore(int(spec.get("max_taps", 25)),
                                int(spec.get("max_depth", 3)))
        return self.record(f"خطوة غير معروفة: {action}", False)
    # ---------------------------------------------------------- استكشاف آلي
    def explore(self, max_taps=25, max_depth=3):
        """وكيل قواعد: ينقر كل عنصر قابل للنقر، يكشف الأزرار الميتة
        والانهيارات والشاشات السوداء، ويرجع. بدون أي نموذج."""
        visited, taps = set(), 0
        self.refresh()
        stack = [(self.last_hash, 0)]
        while stack and taps < max_taps:
            state_hash, depth = stack.pop()
            self.refresh()
            if self.last_hash != state_hash:
                # عدنا لحالة مختلفة؛ أكمل من الحالية إن لم تُزر
                if self.last_hash in visited:
                    continue
                state_hash = self.last_hash
            if state_hash in visited or depth > max_depth:
                continue
            visited.add(state_hash)
            buttons = clickable_nodes(self.nodes, self.package)
            self.record(f"استكشاف شاشة (عمق {depth})", True,
                        f"{len(buttons)} عنصرًا قابلًا للنقر")
            for btn in buttons:
                if taps >= max_taps:
                    break
                label = btn.label or btn.cls.rsplit(".", 1)[-1]
                self.refresh()
                node = find(self.nodes, label) if label else None
                if node is None:
                    continue
                before = self.last_hash
                self.adb.tap(*node.center); taps += 1
                time.sleep(self.settle); self.refresh()
                if self.last_hash == before:
                    fname, _ = self.shot("dead-button")
                    self.bug("زر ميت محتمل", f"«{label}» لم يغيّر الواجهة", fname)
                    self.record(f"نقر استكشافي «{label}»", False, "لا تغيير", fname)
                    continue
                self.record(f"نقر استكشافي «{label}»", True)
                self.check_health(f"بعد {label}")
                if self.package and not self.adb.pid(self.package):
                    self.adb.launch(self.package); time.sleep(2); self.refresh()
                    continue
                if self.last_hash not in visited:
                    stack.append((self.last_hash, depth + 1))
                self.adb.key("back"); time.sleep(self.settle); self.refresh()
                if self.last_hash != state_hash:
                    # الرجوع لم يعدنا؛ أعد الفتح وأكمل بأمان
                    self.adb.launch(self.package); time.sleep(2); self.refresh()
                    break
        self.record("انتهى الاستكشاف", True, f"{taps} نقرة، {len(visited)} شاشة")
        return True
    def run_scenario(self, scenario):
        for spec in scenario.get("steps", []):
            self.step(spec)
        return self.report(scenario.get("name", "اختبار"))
    # ---------------------------------------------------------- التقرير
    def report(self, name):
        passed = sum(1 for s in self.steps if s["ok"])
        summary = {"name": name, "package": self.package,
                   "steps_total": len(self.steps), "steps_passed": passed,
                   "bugs": self.bugs, "steps": self.steps,
                   "ok": passed == len(self.steps) and not self.bugs}
        ai = ai_summary(summary)
        if ai:
            summary["ai_summary"] = ai
        (self.out / "report.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        rows = "".join(
            f"<tr class='{'ok' if s['ok'] else 'bad'}'><td>{'✓' if s['ok'] else '✗'}</td>"
            f"<td>{html.escape(s['action'])}</td><td>{html.escape(s['detail'])}</td>"
            f"<td>{img_tag(s['shot'])}</td></tr>" for s in self.steps)
        bug_rows = "".join(
            f"<li><b>{html.escape(b['kind'])}</b>: {html.escape(b['detail'])}"
            f"<br>{img_tag(b['shot'])}</li>" for b in self.bugs) or "<li>لا أعطال مكتشفة 🎉</li>"
        doc = f"""<!DOCTYPE html><html lang="ar" dir="rtl"><head><meta charset="utf-8">
<title>تقرير مختبر ليث — {html.escape(name)}</title>
<style>body{{font-family:system-ui,Tahoma,sans-serif;background:#0f1420;color:#eef2f7;
margin:0;padding:24px}}h1{{color:#f5c542}}table{{width:100%;border-collapse:collapse;
background:#182032;border-radius:12px;overflow:hidden}}td,th{{padding:10px;
border-bottom:1px solid #26314d;text-align:right}}tr.bad td{{color:#ff8a8a}}
img{{max-width:220px;border-radius:10px;border:1px solid #33415f}}
.card{{background:#182032;border-radius:12px;padding:16px;margin:16px 0}}</style></head>
<body><h1>🧪 تقرير مختبر ليث للجوال</h1>
<p>السيناريو: <b>{html.escape(name)}</b> · الحزمة: <code>{html.escape(self.package or '')}</code>
· نجحت {passed}/{len(self.steps)} خطوة · الأعطال: {len(self.bugs)}</p>
{('<div class=card><h2>ملخص الذكاء الاختياري</h2><p>'+html.escape(ai)+'</p></div>') if ai else ''}
<div class="card"><h2>🐞 الأعطال المكتشفة</h2><ul>{bug_rows}</ul></div>
<table><tr><th></th><th>الخطوة</th><th>التفاصيل</th><th>لقطة</th></tr>{rows}</table>
</body></html>"""
        (self.out / "report.html").write_text(doc, encoding="utf-8")
        md = [f"# تقرير مختبر ليث — {name}", "",
              f"- الحزمة: `{self.package}`", f"- الخطوات: {passed}/{len(self.steps)}",
              f"- الأعطال: {len(self.bugs)}", "", "## الأعطال"]
        md += [f"- **{b['kind']}**: {b['detail']}" for b in self.bugs] or ["- لا أعطال 🎉"]
        md += ["", "## الخطوات"] + [
            f"- {'✓' if s['ok'] else '✗'} {s['action']} {s['detail']}" for s in self.steps]
        (self.out / "report.md").write_text("\n".join(md), encoding="utf-8")
        return summary

def img_tag(fname):
    return f"<img src='screenshots/{html.escape(fname)}'>" if fname else ""

def ai_summary(summary):
    """اختياري تمامًا: نموذج مجاني بمفتاح المستخدم لتلخيص التقرير.
    يعمل مع أي واجهة متوافقة مع OpenAI (Groq/Gemini/OpenRouter...)."""
    key, base = os.environ.get("AI_API_KEY"), os.environ.get("AI_BASE_URL")
    if not key or not base:
        return None
    try:
        body = json.dumps({
            "model": os.environ.get("AI_MODEL", "llama-3.3-70b-versatile"),
            "messages": [{"role": "user", "content":
                "لخّص تقرير اختبار التطبيق التالي بالعربية في 5 أسطر ورتّب الإصلاحات:\n"
                + json.dumps(summary, ensure_ascii=False)[:6000]}]}).encode()
        req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())["choices"][0]["message"]["content"].strip()
    except Exception as e:  # لا يكسر الاختبار أبدًا
        return f"(تعذر ملخص الذكاء الاختياري: {e})"

# ---------------------------------------------------------------- CLI
def apk_package(apk_path):
    """استخراج اسم الحزمة من APK دون أدوات خارجية (بحث في المانيفست الثنائي)."""
    import zipfile
    try:
        with zipfile.ZipFile(apk_path) as z:
            data = z.read("AndroidManifest.xml")
    except Exception:
        return None
    # السلاسل في AXML مخزنة UTF-16LE غالبًا
    text = data.decode("utf-16-le", "ignore") + data.decode("utf-8", "ignore")
    cands = re.findall(r"\b[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*){2,}\b", text)
    bad = ("android.", "androidx.", "com.google.", "kotlin.", "java.", "org.xmlpull")
    cands = [c for c in cands if not c.startswith(bad)]
    return max(set(cands), key=cands.count) if cands else None

def main(argv=None):
    ap = argparse.ArgumentParser(description="مختبر ليث للجوال — اختبار APK مجاني")
    ap.add_argument("--apk", help="مسار ملف APK")
    ap.add_argument("--package", help="اسم الحزمة (يُستخرج من APK إن لم يُعطَ)")
    ap.add_argument("--scenario", default="scenarios/explore-ar.json")
    ap.add_argument("--out", default="laith-report")
    ap.add_argument("--serial", help="رقم الجهاز/المحاكي في adb")
    ap.add_argument("--adb", default=os.environ.get("ADB", "adb"))
    ap.add_argument("--arabic", action="store_true", help="ضبط لغة الجهاز عربية RTL")
    ap.add_argument("--no-install", action="store_true")
    args = ap.parse_args(argv)

    package = args.package or (apk_package(args.apk) if args.apk else None)
    if not package:
        print("✗ حدّد --package أو --apk صالحًا"); return 2
    scenario = json.loads(Path(args.scenario).read_text(encoding="utf-8"))
    adb = Adb(args.serial, args.adb)
    if not adb.wait_boot():
        print("✗ الجهاز/المحاكي لم يقلع"); return 2
    if args.arabic:
        adb.set_locale_arabic()
    if args.apk and not args.no_install:
        ok, detail = adb.install(args.apk)
        print(("✓ ثُبّت " if ok else "✗ فشل التثبيت ") + detail)
        if not ok:
            return 2
    adb.clear_logcat()
    tester = Tester(adb, package, args.out)
    summary = tester.run_scenario(scenario)
    print(f"\nالنتيجة: {summary['steps_passed']}/{summary['steps_total']} خطوة، "
          f"{len(summary['bugs'])} عطل — التقرير في {args.out}/report.html")
    return 0 if summary["ok"] else 1

if __name__ == "__main__":
    sys.exit(main())
