#!/usr/bin/env bash
# 构建 PowerLens Android APK（不依赖 Gradle：aapt2 + javac + d8 + zipalign + apksigner）
# 依赖：JDK 17（含 javac/keytool）、Android SDK（build-tools + platforms/android-34）
# 用法：ANDROID_HOME=~/android-sdk JAVA_HOME=~/jdk17 bash scripts/build_android.sh
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
ANDROID_HOME="${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/android-sdk}}"
if [ ! -d "$ANDROID_HOME/build-tools" ]; then
  echo "[PowerLens] 找不到 Android SDK: $ANDROID_HOME" >&2
  exit 1
fi
BT="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -1)"
if [ -d "$ANDROID_HOME/platforms/android-34" ]; then
  PLATFORM_JAR="$ANDROID_HOME/platforms/android-34/android.jar"
else
  PLATFORM_JAR="$(ls -d "$ANDROID_HOME"/platforms/android-*/android.jar | sort -V | tail -1)"
fi
JAVA_BIN="${JAVA_HOME:+$JAVA_HOME/bin/}"
if [ ! -x "${JAVA_BIN}javac" ]; then
  JAVA_BIN=""
fi
if [ -n "${JAVA_HOME:-}" ] && [ -d "$JAVA_HOME/bin" ]; then
  export PATH="$JAVA_HOME/bin:$PATH"   # d8 / apksigner 内部调用 java，需优先用 JDK 17
fi
AAPT2="$BT/aapt2"; ZIPALIGN="$BT/zipalign"; APKSIGNER="$BT/apksigner"; D8="$BT/d8"
OUT="$ROOT/dist"; WORK="$ROOT/build/android"; ASSETS="$ROOT/android/assets"

echo "[PowerLens] build-tools: $BT"
echo "[PowerLens] platform:    $PLATFORM_JAR"

rm -rf "$WORK"
mkdir -p "$WORK/classes" "$WORK/dex" "$OUT" "$ASSETS/web/static"
rm -f "$ROOT/android"/assets/web/*.html "$ASSETS"/web/static/*

# 1) 同步面板资源（index.html 使用相对路径 static/...，与 HTTP 服务 /static/... 路由一致）
cp "$ROOT/powerlens/web/index.html" "$ASSETS/web/index.html"
cp "$ROOT/powerlens/web/style.css"  "$ASSETS/web/static/style.css"
cp "$ROOT/powerlens/web/app.js"     "$ASSETS/web/static/app.js"

# 2) 编译并链接资源
"$AAPT2" compile --dir "$ROOT/android/res" -o "$WORK/res.zip"
"$AAPT2" link \
  "$WORK/res.zip" \
  -o "$WORK/base.apk" \
  -I "$PLATFORM_JAR" \
  --manifest "$ROOT/android/AndroidManifest.xml" \
  -A "$ROOT/android/assets" \
  --min-sdk-version 26 \
  --target-sdk-version 34 \
  --version-code 1 --version-name 0.1.0

# 3) 编译 Java（Java 8 字节码，兼容 d8）
mkdir -p "$WORK/classes"
"${JAVA_BIN}javac" --release 8 -encoding UTF-8 -Xlint:-options \
  -classpath "$PLATFORM_JAR" -d "$WORK/classes" \
  $(find "$ROOT/android/src" -name "*.java")

# 4) dex
"$D8" --release --lib "$PLATFORM_JAR" --min-api 26 --output "$WORK/dex" \
  $(find "$WORK/classes" -name "*.class")

# 5) 打包 classes.dex
cp "$WORK/base.apk" "$WORK/unsigned.apk"
( cd "$WORK/dex" && zip -q -u "$WORK/unsigned.apk" classes.dex )
"$ZIPALIGN" -f 4 "$WORK/unsigned.apk" "$WORK/aligned.apk"

# 6) 签名（仓库自带调试证书，保证每次构建签名一致、可覆盖安装；上架请换正式证书）
KS="${POWERLENS_KEYSTORE:-$ROOT/android/powerlens-debug.keystore}"
if [ ! -f "$KS" ]; then
  "${JAVA_BIN}keytool" -genkeypair -keystore "$KS" -alias powerlens -keyalg RSA -keysize 2048 \
    -validity 10000 -storepass powerlens123 -keypass powerlens123 \
    -dname "CN=PowerLens, OU=Debug, O=PowerLens, C=CN" >/dev/null 2>&1
fi
APK="$OUT/PowerLens-Android.apk"
"$APKSIGNER" sign --ks "$KS" --ks-pass pass:powerlens123 --key-pass pass:powerlens123 \
  --ks-key-alias powerlens --out "$APK" "$WORK/aligned.apk"
"$APKSIGNER" verify --print-certs "$APK" | head -n 3
ls -lh "$APK"
