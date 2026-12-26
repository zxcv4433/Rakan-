#!/usr/bin/env python3
"""يعدّل android/app/src/main/AndroidManifest.xml الذي يولّده `flutter create`:
  - صلاحية الإنترنت (غير موجودة في نسخة release افتراضياً!)
  - السماح بـ http للخادم المحلي (192.168.x.x / 127.0.0.1)
  - اسم التطبيق بالعربية
  - queries لفتح الاتصال وواتساب والروابط (Android 11+)
آمن للتشغيل أكثر من مرة."""
import re
import sys
from pathlib import Path

path = Path(sys.argv[1] if len(sys.argv) > 1 else "android/app/src/main/AndroidManifest.xml")
xml = path.read_text(encoding="utf-8")
orig = xml

if "android.permission.INTERNET" not in xml:
    xml = re.sub(r"(<manifest[^>]*>)", r'\1\n    <uses-permission android:name="android.permission.INTERNET"/>', xml, count=1)

app_tag = re.search(r"<application\b[^>]*>", xml)
if not app_tag:
    sys.exit("لم أجد وسم <application> في الـ Manifest")
tag = app_tag.group(0)
new_tag = tag
if "usesCleartextTraffic" not in new_tag:
    new_tag = new_tag.replace("<application", '<application android:usesCleartextTraffic="true"', 1)
new_tag = re.sub(r'android:label="[^"]*"', 'android:label="تاجرلي"', new_tag)
xml = xml.replace(tag, new_tag, 1)

extra = """
        <intent><action android:name="android.intent.action.VIEW"/><data android:scheme="tel"/></intent>
        <intent><action android:name="android.intent.action.VIEW"/><data android:scheme="https"/></intent>
        <intent><action android:name="android.intent.action.VIEW"/><data android:scheme="http"/></intent>
        <package android:name="com.whatsapp"/>
        <package android:name="com.whatsapp.w4b"/>"""
if "<queries>" in xml:
    if 'android:scheme="tel"' not in xml:
        xml = xml.replace("<queries>", "<queries>" + extra, 1)
else:
    xml = xml.replace("</manifest>", "    <queries>" + extra + "\n    </queries>\n</manifest>", 1)

if xml != orig:
    path.write_text(xml, encoding="utf-8")
    print("تم تعديل", path)
else:
    print("لا حاجة لتعديل — الملف محدَّث مسبقاً")
