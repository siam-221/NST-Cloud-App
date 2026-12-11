# NST Cloud — Android App (Hybrid APK)

This is an installable Android application project for NST Cloud. It is **not** a Windows desktop app and it does not require public hosting, a VPS, a domain, or a hosted backend.

The APK contains a native Kotlin Android shell, an embedded Python 3.11 runtime, and the Flask + Telethon backend. The responsive HTML/CSS/JavaScript interface runs inside the app's WebView and talks only to the Flask server on `127.0.0.1:8765`.

## App architecture

- Android app shell: Kotlin + AndroidX Activity + WebView.
- Embedded Python runtime: Chaquopy 17.2.0, Python 3.11.
- Local backend: Flask, listening only on `127.0.0.1:8765`.
- Telegram integration: Telethon / MTProto user account client.
- Local index: SQLite in Android app-private storage.
- Main file storage: the signed-in Telegram account's Saved Messages.
- Telegram API credentials and Telethon StringSession: AES-GCM encrypted with an Android Keystore key.
- Android file picker is used for uploads; Android DownloadManager handles downloads.
- No public server receives the Telegram code, 2FA password, API Hash, session, or files.

The app may temporarily stage an upload or download in its own private cache while transferring it. The durable file payloads and NST Cloud recovery markers are sent to Saved Messages.

## Android requirements

- Android 8.0 (API 26) or later.
- Internet access for Telegram Login, upload, download, and recovery.
- The app is built for ARM and emulator ABIs (`arm64-v8a`, `armeabi-v7a`, `x86_64`, `x86`).

## Get Telegram API credentials

1. Open `https://my.telegram.org` in a browser.
2. Sign in using a Telegram account you control.
3. Open **API development tools** and create an application.
4. Use `NST Cloud` as the app title and `nstcloud` as the short name. Select **Android** as platform when that option is shown.
5. Copy the numeric `api_id` and 32-character `api_hash`.
6. Launch NST Cloud. On first launch, open API Settings and enter both values.
7. The app encrypts them locally with Android Keystore. You do not need to edit a `.env` file on Android.

Never share your API Hash, Telegram login code, or Telegram 2-Step Verification password. Keep your Telegram account protected.

## Build an installable APK with GitHub Actions (recommended)

The repository includes `.github/workflows/build-android.yml`.

1. Create a GitHub repository.
2. Extract this ZIP and upload **all contents of the `NST-Cloud-Android` folder** to the repository root. Include the hidden `.github` folder and its workflow file.
3. Open the repository's **Actions** tab.
4. Select **Build NST Cloud Android APK** and press **Run workflow**. A push to the `main` branch also triggers a build.
5. When the build completes, open that workflow run and download the artifact named `NST-Cloud-Android-debug-apk`.
6. Extract the artifact and install `app-debug.apk` on your Android phone. Android may ask you to allow installation from the app used to download/open the APK.

The workflow creates a debug-signed APK for personal testing. It is not a Play Store release build. The uploaded artifact is retained for 14 days by GitHub Actions; save a copy of the APK you build.

## Build locally with Android Studio

Requirements:

- Android Studio with Android SDK Platform 36 and Build Tools 36.0.0.
- JDK 17.
- Gradle 8.13 available to Android Studio / on PATH (this source archive does not include a Gradle Wrapper JAR).
- Python 3.11 on the build machine for Chaquopy's build setup.
- Internet connection during the first sync/build to download Gradle, Android, Chaquopy, and Python dependencies.

Open this folder in Android Studio, configure it to use Gradle 8.13, sync, then select **Build → Build Bundle(s) / APK(s) → Build APK(s)**. The output is `app/build/outputs/apk/debug/app-debug.apk`.

## Local data and recovery

The SQLite index and encrypted settings live in the Android app's private files directory. Android backup is disabled for this app. If local app data is erased or the app is reinstalled, install NST Cloud again, enter your Telegram API credentials, sign in to the same Telegram account, and run **Cloud → Sync & recovery**. Recovery depends on the NST Cloud metadata markers and file messages still existing in Saved Messages.

Saved Messages is a Telegram cloud chat, not a Secret Chat or an end-to-end encrypted vault. Telegram or the account owner can delete messages; NST Cloud cannot restore deleted Telegram messages. Telegram account access and Telegram's current file upload limits are required.

## Build verification status

The project source, Python syntax, JavaScript syntax, and Android XML files were checked in the creation environment. That environment does not contain Android SDK or Gradle, so an APK could not be compiled or device-tested in this session. Use the included GitHub Actions workflow or the local Android Studio setup above to create the installable APK.
