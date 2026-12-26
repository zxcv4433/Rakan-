#!/usr/bin/env bash
# تشغيل خادم تاجرلي:  bash run.sh
cd "$(dirname "$0")"
export TAJIRLY_DB="${TAJIRLY_DB:-sqlite:///$PWD/tajirly.db}"
export TAJIRLY_SECRET_FILE="${TAJIRLY_SECRET_FILE:-$PWD/.secret}"
# بعد إنشاء حسابك أغلق التسجيل:  TAJIRLY_ALLOW_REGISTER=0 bash run.sh
exec python3 -m uvicorn app.main:app --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}"
