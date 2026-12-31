#!/usr/bin/env python3
"""Apply MyTailor logout/login fixes (from v4.2.9 patch) onto v4.3.2 source.

Usage: python3 apply_patch.py [app_root]
  app_root defaults to ./app-src if present, else current directory.
  Expects <app_root>/lib/data.dart, <app_root>/lib/main.dart,
  <app_root>/pubspec.yaml. Bumps version to 4.3.3+66.
Anchored search/replace: fails loudly (exit 1, no partial writes for
that file) if an anchor is missing; idempotent (already-applied
hunks are skipped).
"""
import pathlib, re, sys

TARGET_VERSION = "4.3.3+66"
PATCHES = [
    ('data.dart', 'login-notify',
     '      if (result == LoginResult.success) {\n        if (!cloudSignedIn) syncWaitingInternet = pendingSync;\n        await finishStartupLoading();\n      } else {',
     '      if (result == LoginResult.success) {\n        if (!cloudSignedIn) syncWaitingInternet = pendingSync;\n        await finishStartupLoading();\n        // v4.2.9: guarantee root gate sees signed-in state now.\n        notifyListeners();\n      } else {'),
    ('data.dart', 'logout-instant+refreshAuthGate',
     "  Future<void> logout() async {\n    if (currentAccount != null) {\n      _log('logout', 'Logged out');\n      _rememberCurrentDataset();\n      try {\n        await _save();\n      } catch (_) {}\n      // Best effort: upload pending changes before the cloud session ends.\n      // Anything left stays pending on this phone and uploads at the next\n      // login / when internet returns while logged in.\n      if (pendingSync) {\n        try {\n          await syncNow().timeout(const Duration(seconds: 15));\n        } catch (_) {}\n      }\n    }\n    onboarded = false;\n    signedInAccountId = null;\n    _pendingPasswordAccountId = null;\n    // Admin flags + restore-checked state belong to the session that\n    // just ended; the next login (same or different account) starts\n    // clean and re-checks the cloud backup.\n    _clearAdminCloudFlags();\n    _clearRestoreState();\n    await _cloudSignOut();\n    await saveSettings();\n    notifyListeners();\n  }\n}\n\nfinal Store store",
     "  bool _logoutInFlight = false;\n\n  /// v4.2.9: logout is INSTANT on a single tap. The old flow awaited\n  /// local save + a 15s cloud sync + a 10s Firebase sign-out BEFORE\n  /// flipping the signed-in state, so the button looked dead for\n  /// seconds and repeated taps queued more slow work. Now the state\n  /// flips and the UI returns to Welcome immediately; save/settings/\n  /// cloud sign-out finish in the background. Pending cloud changes\n  /// stay pending on this phone and upload at the next login (the\n  /// same documented fallback as before). Repeated taps are ignored.\n  Future<void> logout() async {\n    if (_logoutInFlight) return;\n    _logoutInFlight = true;\n    final hadAccount = currentAccount != null;\n    final leavingUid = cloudReady ? _auth.currentUser?.uid : null;\n    if (hadAccount) {\n      _log('logout', 'Logged out');\n      _rememberCurrentDataset();\n    }\n    onboarded = false;\n    signedInAccountId = null;\n    _pendingPasswordAccountId = null;\n    // Admin flags + restore-checked state belong to the session that\n    // just ended; the next login (same or different account) starts\n    // clean and re-checks the cloud backup.\n    _clearAdminCloudFlags();\n    _clearRestoreState();\n    _stopCloudListeners();\n    cloudSignedIn = false;\n    cloudUid = null;\n    cloudUsers = [];\n    tailorListingsCache = [];\n    tailorListingsLoaded = false;\n    tailorListingsError = null;\n    // Immediate navigation: root gate rebuilds to Welcome right now.\n    notifyListeners();\n    unawaited(() async {\n      try {\n        if (hadAccount) {\n          try {\n            await _save();\n          } catch (_) {}\n        }\n        await saveSettings();\n        // Only end the Firebase session if it is still the one that\n        // logged out and nobody has signed in again meanwhile — a\n        // fast re-login must never be signed out by this cleanup.\n        if (signedInAccountId == null &&\n            cloudReady &&\n            _auth.currentUser?.uid == leavingUid &&\n            leavingUid != null) {\n          try {\n            await _auth.signOut().timeout(const Duration(seconds: 10));\n          } catch (_) {}\n        }\n      } finally {\n        _logoutInFlight = false;\n      }\n    }());\n  }\n\n  /// v4.2.9: force the root auth gate to re-evaluate right now.\n  /// Used after a successful login so the app proceeds to Home\n  /// automatically instead of sitting on the success tick until the\n  /// user closes and reopens the app.\n  void refreshAuthGate() {\n    cancelStartupLoading();\n    notifyListeners();\n  }\n}\n\nfinal Store store"),
    ('main.dart', 'login-tick-watchdog',
     '      case LoginResult.success:\n        setState(() => _success = true);\n        await Future<void>.delayed(const Duration(milliseconds: 750));\n        if (mounted) Navigator.popUntil(context, (r) => r.isFirst);\n      case LoginResult.notFound:',
     '      case LoginResult.success:\n        // v4.2.9: the tick must never stick. Root gate is forced to\n        // re-evaluate immediately (Home/UserHome/Locked as account\n        // dictates), tick shows briefly, then any still-mounted\n        // login route is popped. Watchdog repeats both once more\n        // so no restart is ever needed after a successful login.\n        setState(() => _success = true);\n        store.refreshAuthGate();\n        await Future<void>.delayed(const Duration(milliseconds: 650));\n        if (!mounted) return;\n        store.refreshAuthGate();\n        Navigator.popUntil(context, (r) => r.isFirst);\n        await Future<void>.delayed(const Duration(milliseconds: 600));\n        if (!mounted) return;\n        store.refreshAuthGate();\n        Navigator.popUntil(context, (r) => r.isFirst);\n      case LoginResult.notFound:'),
    ('main.dart', 'signup-refreshAuthGate',
     '                  throw const ButtonActionFailed();\n                }\n                if (context.mounted) {\n                  Navigator.popUntil(context, (r) => r.isFirst);\n                }\n              },',
     '                  throw const ButtonActionFailed();\n                }\n                store.refreshAuthGate();\n                if (context.mounted) {\n                  Navigator.popUntil(context, (r) => r.isFirst);\n                }\n              },'),
]


def main():
    root = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else (
        pathlib.Path("app-src") if pathlib.Path("app-src/lib").is_dir() else pathlib.Path("."))
    files = {}
    for fname in ("data.dart", "main.dart"):
        p = root / "lib" / fname
        if not p.is_file():
            print(f"ERROR: missing {p}", file=sys.stderr); return 1
        files[fname] = [p, p.read_text()]
    pub = root / "pubspec.yaml"
    if not pub.is_file():
        print(f"ERROR: missing {pub}", file=sys.stderr); return 1

    for fname, name, old, new in PATCHES:
        text = files[fname][1]
        if new in text:
            print(f"skip (already applied): {fname} {name}")
            continue
        count = text.count(old)
        if count != 1:
            print(f"ERROR: anchor for {fname} {name} found {count} times "
                  f"(expected 1). Source may have diverged; patch NOT applied.",
                  file=sys.stderr)
            return 1
        files[fname][1] = text.replace(old, new, 1)
        print(f"applied: {fname} {name}")

    pub_text = pub.read_text()
    new_pub, n = re.subn(r"^version:.*$", f"version: {TARGET_VERSION}",
                         pub_text, count=1, flags=re.M)
    if n != 1:
        print("ERROR: no version line in pubspec.yaml", file=sys.stderr); return 1

    for p, text in files.values():
        p.write_text(text)
    pub.write_text(new_pub)
    print(f"version -> {TARGET_VERSION}")
    print("OK")
    return 0

if __name__ == "__main__":
    sys.exit(main())
