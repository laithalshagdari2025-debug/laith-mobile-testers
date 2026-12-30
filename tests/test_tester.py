#!/usr/bin/env python3
"""اختبارات وحدة + محاكاة كاملة بـ adb وهمي. شغّل: python3 tests/test_tester.py"""
import json, os, subprocess, sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
from laith_tester import normalize, parse_hierarchy, find, png_stats, is_black_screen, apk_package
from fake_adb import png

fails = []
def check(name, cond):
    print(("✓" if cond else "✗"), name)
    if not cond: fails.append(name)

check("تطبيع همزات/تاء", normalize("الإعدادات") == normalize("الاعدادات")
      and normalize("مدرسة") == normalize("مدرسه") and normalize("١٢٣") == "123")
nodes = parse_hierarchy('<hierarchy><node text="تسجيل الدخول" content-desc="" resource-id="id/login" '
                        'class="B" package="p" clickable="true" enabled="true" bounds="[0,0][100,50]"/></hierarchy>')
check("بحث عربي مطبّع", find(nodes, "تسجيل الدّخول") is not None)
check("كشف شاشة سوداء", is_black_screen(png_stats(png((0, 0, 0)))))
check("شاشة بيضاء ليست سوداء", not is_black_screen(png_stats(png((250, 250, 250)))))

apk = os.environ.get("TEST_APK")
if apk and Path(apk).exists():
    pkg = apk_package(apk)
    print("  حزمة APK المستخرجة:", pkg)
    check("استخراج حزمة APK حقيقي", bool(pkg) and "." in pkg)

# محاكاة كاملة: فتح + استكشاف يكشف الزر الميت والشاشة السوداء
with tempfile.TemporaryDirectory() as td:
    env = dict(os.environ, FAKE_STATE=f"{td}/state")
    scenario = Path(td) / "s.json"
    scenario.write_text(json.dumps({"name": "محاكاة", "steps": [
        {"action": "launch", "wait": 0.1},
        {"action": "assert_text", "text": "الموجز"},
        {"action": "explore", "max_taps": 10, "max_depth": 2}]}, ensure_ascii=False))
    fake = Path(__file__).parent / "fake_adb.py"
    fake.chmod(0o755)
    p = subprocess.run([sys.executable, str(Path(__file__).parent.parent / "laith_tester.py"),
                        "--package", "com.laithdigital.agent", "--scenario", str(scenario),
                        "--out", f"{td}/report", "--adb", str(fake), "--no-install"],
                       capture_output=True, text=True, env=env)
    print(p.stdout)
    rep = json.loads(Path(f"{td}/report/report.json").read_text(encoding="utf-8"))
    kinds = [b["kind"] for b in rep["bugs"]]
    check("كشف الزر الميت", "زر ميت محتمل" in kinds)
    check("كشف الشاشة السوداء", "شاشة سوداء" in kinds)
    check("تقرير HTML عربي RTL", 'dir="rtl"' in Path(f"{td}/report/report.html").read_text(encoding="utf-8"))
    check("لقطات محفوظة", len(list(Path(f"{td}/report/screenshots").glob("*.png"))) >= 2)

print("\nالنتيجة:", "كلها ناجحة ✓" if not fails else f"فشل: {fails}")
sys.exit(1 if fails else 0)
