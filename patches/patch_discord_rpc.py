#!/usr/bin/env python3
"""Add an optional Discord Rich Presence toggle to a NetherSX2/AetherSX2 APK.

Adds "Show game on Discord" (off by default) to App Settings > General. While it
is on, the running game's name, cover and elapsed time are shown on Discord via
the Discord app installed on the same device. There is no login.

Needs, besides Java and Python:
  * the Android SDK (a platform and build-tools) and NDK
  * the Discord Social SDK 1.10+ for Android (discord_partner_sdk.aar). Its licence
    does not allow redistribution, so download it from the Discord Developer Portal
    and put it in decomp/lib, or pass --sdk
  * a Discord application ID, from --app-id or DISCORD_APPLICATION_ID. It is public,
    not a secret
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from patch_ra_host import (
    BUNDLED_LIB_DIR,
    PKG_PATH,
    SCRIPT_DIR,
    align_apk,
    default_tool,
    run,
    strip_conflicting_final,
    tool_cmd,
)

SOURCE_DIR = SCRIPT_DIR / "discord"
PRESENCE_CLASS = f"L{PKG_PATH}/DiscordPresence;"
MIN_SDK = 26

PREFERENCE = (
    '        <SwitchPreferenceCompat app:defaultValue="false" app:iconSpaceReserved="false" '
    'app:key="UI/DiscordRichPresence" '
    'app:summary="Shows the game you are playing on your Discord profile. '
    'Requires the Discord app to be installed and signed in on this device." '
    'app:title="Show game on Discord" />\n'
)

# The SDK's network monitor throws without ACCESS_NETWORK_STATE, which NetherSX2 strips.
PERMISSION = "android.permission.ACCESS_NETWORK_STATE"

# Lets the app see Discord and its RPC service on Android 11+.
QUERIES = (
    "    <queries>\n"
    '        <package android:name="com.discord"/>\n'
    "        <intent>\n"
    '            <action android:name="com.discord.socialsdk.rpc.IDiscordRpcService"/>\n'
    "        </intent>\n"
    "    </queries>\n"
)


def insert(path: Path, pattern: str, addition: str, *, before: bool = False) -> None:
    """Insert text next to the one place matching pattern, or stop if it isn't unique."""
    text = path.read_text(encoding="utf-8")
    matches = list(re.finditer(pattern, text, re.MULTILINE | re.DOTALL))
    if len(matches) != 1:
        raise SystemExit(f"Expected one match for {pattern!r} in {path.name}, found {len(matches)}")
    at = matches[0].start() if before else matches[0].end()
    path.write_text(text[:at] + addition + text[at:], encoding="utf-8")


def patch_decoded_dir(decoded: Path) -> None:
    native_library = next(decoded.glob(f"smali*/{PKG_PATH}/NativeLibrary.smali"), None)
    if native_library is None:
        raise SystemExit("Could not find NativeLibrary.smali")
    if PRESENCE_CLASS in native_library.read_text(encoding="utf-8"):
        raise SystemExit("This APK already has the Discord patch")

    # onGameChanged(path, serial, title, crc)
    insert(
        native_library,
        r"^\.method [^\n]*\bonGameChanged\(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;I\)V\n"
        r"    \.locals \d+\n",
        f"\n    invoke-static {{p0, p1, p2}}, {PRESENCE_CLASS}->onGameChanged"
        "(Ljava/lang/String;Ljava/lang/String;Ljava/lang/String;)V\n",
    )
    insert(
        native_library.with_name("EmulationActivity.smali"),
        r"^    invoke-super \{p0, p1\}, [^\n]*->onCreate\(Landroid/os/Bundle;\)V\n",
        f"\n    invoke-static {{p0}}, {PRESENCE_CLASS}->attach(Landroid/app/Activity;)V\n",
    )
    insert(
        decoded / "res/xml/general_preferences.xml",
        r'^[^\n]*app:key="UI/Theme"[^\n]*/>\n',
        PREFERENCE,
    )

    manifest = decoded / "AndroidManifest.xml"
    additions = QUERIES
    if PERMISSION not in manifest.read_text(encoding="utf-8"):
        additions = f'    <uses-permission android:name="{PERMISSION}"/>\n' + additions
    insert(manifest, r"^    <application ", additions, before=True)

    strip_conflicting_final(sorted(decoded.glob("smali*")))


def newest(parent: Path, needed: str, label: str) -> Path:
    found = [p for p in parent.glob("*") if (p / needed).exists()]
    if not found:
        raise SystemExit(f"{label} not found in {parent}")
    return max(found, key=lambda p: [int(n) for n in re.findall(r"\d+", p.name)])


def find_android_home() -> Path:
    candidates = [os.environ.get("ANDROID_HOME"), os.environ.get("ANDROID_SDK_ROOT")]
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(os.path.join(os.environ["LOCALAPPDATA"], "Android", "Sdk"))
    candidates += [Path.home() / "Android/Sdk", Path.home() / "Library/Android/sdk"]
    for candidate in candidates:
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    raise SystemExit("Android SDK not found, set ANDROID_HOME")


def build_components(sdk_aar: Path, app_id: int, work: Path, decoded: Path) -> None:
    """Compile the Java class and JNI bridge and add them, with the SDK, to the decoded APK."""
    android_home = find_android_home()
    android_jar = newest(android_home / "platforms", "android.jar", "Android platform") / "android.jar"
    d8_jar = newest(android_home / "build-tools", "lib/d8.jar", "Android build-tools") / "lib/d8.jar"
    ndk = newest(android_home / "ndk", "toolchains/llvm/prebuilt", "Android NDK")
    toolchain = next((ndk / "toolchains/llvm/prebuilt").iterdir())
    clang = toolchain / "bin" / ("clang++.exe" if os.name == "nt" else "clang++")

    aar = work / "aar"
    with zipfile.ZipFile(sdk_aar) as z:
        z.extractall(aar)
    jars = sorted((aar / "libs").glob("*.jar"))
    include = aar / "prefab/modules/discord_partner_sdk/include"
    sdk_so = aar / "jni/arm64-v8a/libdiscord_partner_sdk.so"

    classes = work / "classes"
    run(
        ["javac", "--release", "11", "-d", str(classes)]
        + ["-cp", os.pathsep.join(map(str, [android_jar, *jars]))]
        + [str(SOURCE_DIR / "DiscordPresence.java")]
    )
    dex = work / "dex"
    dex.mkdir()
    run(
        ["java", "-cp", str(d8_jar), "com.android.tools.r8.D8", "--release"]
        + ["--min-api", str(MIN_SDK), "--lib", str(android_jar), "--output", str(dex)]
        + [str(p) for p in classes.rglob("*.class")]
        + [str(j) for j in jars]
    )
    if [p.name for p in dex.iterdir()] != ["classes.dex"]:
        raise SystemExit("Expected the Discord classes to fit in one dex file")
    # apktool packs loose .dex files as they are; use the number after the APK's own.
    number = len(list(decoded.glob("smali*"))) + 1
    shutil.copyfile(dex / "classes.dex", decoded / f"classes{number}.dex")

    lib_dir = decoded / "lib/arm64-v8a"
    run(
        [str(clang), f"--target=aarch64-linux-android{MIN_SDK}", "-std=c++17", "-O2", "-shared", "-fPIC"]
        + ["-fvisibility=hidden", "-static-libstdc++", "-Wall", "-Wl,-s,-z,max-page-size=16384"]
        + [f"-DDISCORD_APP_ID={app_id}ULL", "-I", str(include)]
        + [str(SOURCE_DIR / "discord_presence.cpp"), str(sdk_so), "-llog"]
        + ["-o", str(lib_dir / "libdiscordpresence.so")]
    )
    shutil.copyfile(sdk_so, lib_dir / sdk_so.name)


def patch_apk(args: argparse.Namespace) -> None:
    input_apk = args.input.resolve()
    output_apk = (args.output or input_apk.with_name(f"{input_apk.stem}-discord.apk")).resolve()
    if not input_apk.is_file():
        raise SystemExit(f"Input APK not found: {input_apk}")
    if not args.sdk.is_file():
        raise SystemExit(
            f"Discord Social SDK not found: {args.sdk}\n"
            "Download it from the Discord Developer Portal (your app > Discord Social SDK), "
            "then put discord_partner_sdk.aar there or pass --sdk"
        )
    if not args.app_id.isdigit() or int(args.app_id) == 0:
        raise SystemExit("Set a Discord application ID with --app-id or DISCORD_APPLICATION_ID")
    if not args.keystore.is_file():
        raise SystemExit(f"Keystore not found: {args.keystore}")
    apktool = tool_cmd(args.apktool, "apktool")
    apksigner = tool_cmd(args.apksigner, "apksigner")

    with tempfile.TemporaryDirectory(prefix="nethersx2-discord-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp).resolve()
        decoded = work / "decoded"
        unsigned = work / "unsigned.apk"
        aligned = work / "aligned.apk"
        framework = ["--frame-path", str(work / "framework")]

        run(apktool + ["d", "-f", *framework, "-o", str(decoded), str(input_apk)])
        patch_decoded_dir(decoded)
        build_components(args.sdk.resolve(), int(args.app_id), work, decoded)
        run(apktool + ["b", "--use-aapt2", *framework, "-o", str(unsigned), str(decoded)])
        align_apk(unsigned, aligned)
        run(
            apksigner
            + ["sign", "--ks", str(args.keystore.resolve())]
            + ["--ks-pass", f"pass:{args.ks_pass}", "--key-pass", f"pass:{args.key_pass}"]
            + ["--out", str(output_apk), str(aligned)]
        )
        run(apksigner + ["verify", str(output_apk)])
    print(f"patched APK: {output_apk}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Add a Discord Rich Presence toggle to a NetherSX2 APK.")
    parser.add_argument("input", type=Path, help="Input APK")
    parser.add_argument("-o", "--output", type=Path, help="Output APK path")
    parser.add_argument(
        "--app-id",
        default=os.environ.get("DISCORD_APPLICATION_ID", ""),
        help="Discord application ID. Defaults to DISCORD_APPLICATION_ID.",
    )
    parser.add_argument(
        "--sdk",
        type=Path,
        default=BUNDLED_LIB_DIR / "discord_partner_sdk.aar",
        help="Discord Social SDK AAR. Defaults to decomp/lib/discord_partner_sdk.aar.",
    )
    parser.add_argument("--apktool", default=default_tool("apktool", "apktool.jar"))
    parser.add_argument("--apksigner", default=default_tool("apksigner", "apksigner.jar"))
    parser.add_argument("--keystore", type=Path, default=BUNDLED_LIB_DIR / "android.jks")
    parser.add_argument("--ks-pass", default="android_sign")
    parser.add_argument("--key-pass", default="android_sign_alias")
    return parser.parse_args()


if __name__ == "__main__":
    patch_apk(parse_args())
