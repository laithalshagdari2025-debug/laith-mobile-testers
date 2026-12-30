#!/usr/bin/env python3
"""adb وهمي لاختبار الأداة محليًا دون محاكي: شاشتان وزر ميت وشاشة سوداء."""
import os, struct, sys, zlib

STATE = os.environ.get("FAKE_STATE", "/tmp/laith_fake_state")
def get():
    try: return open(STATE).read().strip()
    except OSError: return "home"
def put(s): open(STATE, "w").write(s)

def node(text, bounds, clickable="true"):
    return (f'<node text="{text}" content-desc="" resource-id="" class="android.widget.Button" '
            f'package="com.laithdigital.agent" clickable="{clickable}" enabled="true" bounds="{bounds}"/>')

SCREENS = {
 "home": node("وكيل ليث", "[0,0][1080,200]", "false") + node("الموجز", "[100,300][980,450]")
         + node("زر ميت", "[100,500][980,650]") + node("الإعدادات", "[100,700][980,850]"),
 "feed": node("الموجز على اهتماماتك", "[0,0][1080,200]", "false") + node("خبر تقني", "[100,300][980,450]"),
 "settings": node("الإعدادات", "[0,0][1080,200]", "false"),
}
def png(rgb, w=90, h=160):
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def chunk(k, d):
        c = k + d
        return struct.pack(">I", len(d)) + c + struct.pack(">I", zlib.crc32(c) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))

if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["install"]:
        print("Success")
    elif args[:2] == ["exec-out", "cat"]:
        print(f'<?xml version="1.0"?><hierarchy>{SCREENS[get()]}</hierarchy>')
    elif args[:2] == ["exec-out", "screencap"]:
        # شاشة الإعدادات سوداء عمدًا لاختبار الكشف
        sys.stdout.buffer.write(png((0, 0, 0) if get() == "settings" else (240, 240, 245)))
    elif args[:1] == ["logcat"]:
        if "-d" in args: print("I ActivityManager: Displayed com.laithdigital.agent/.Main")
    elif args[:1] == ["shell"]:
        s = args[1:]
        if s[:2] == ["getprop", "sys.boot_completed"]: print("1")
        elif s[:1] == ["pidof"]: print("4242")
        elif s[:2] == ["wm", "size"]: print("Physical size: 1080x1920")
        elif s[:2] == ["input", "tap"]:
            x, y = int(s[2]), int(s[3])
            if get() == "home" and 300 <= y <= 450: put("feed")
            elif get() == "home" and 700 <= y <= 850: put("settings")
            # الزر الميت (500-650) لا يفعل شيئًا عمدًا
        elif s[:2] == ["input", "keyevent"] and s[2] == "4":
            put("home")
    sys.exit(0)
