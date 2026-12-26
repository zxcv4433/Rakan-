#!/usr/bin/env bash
# شغّله مرة واحدة داخل مجلد app بعد تثبيت Flutter:  bash tools/setup_android.sh
set -euo pipefail
cd "$(dirname "$0")/.."

command -v flutter >/dev/null || { echo "Flutter غير مثبّت"; exit 1; }

if [ ! -d android ]; then
  flutter create --platforms=android --project-name tajirly --org com.tajirly --no-overwrite .
fi
python3 tools/patch_android.py android/app/src/main/AndroidManifest.xml
flutter pub get
dart run flutter_launcher_icons
echo "جاهز. للبناء:  flutter build apk --release"
