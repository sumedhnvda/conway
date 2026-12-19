# Conway 0.3.0 for Linux

Conway opens your Android phone in a resizable desktop window. Click to tap, drag to swipe, scroll and type. Pair over a trusted Wi-Fi network or use a USB data cable. The mirror works without a Conway account, hosted service or Android app. The optional Android companion guides you through setup and adds optional notifications, replies and call alerts.

![Conway desktop](previews/desktop.png)

## Install

Use an ordinary Linux desktop account. The graphical app uses Python 3.9 or newer at `/usr/bin/python3`, PyGObject, GTK 4.8 or newer, SVG support and an X11 or Wayland display. Wi-Fi requires the Linux ip command from iproute2. Install libqrencode 4 for QR pairing. Without it, Conway offers six-digit pairing.

| Distribution | Desktop dependencies |
| --- | --- |
| Fedora | `sudo dnf install python3 python3-gobject gtk4 librsvg2 qrencode-libs iproute` |
| Debian / Ubuntu | `sudo apt install python3 python3-gi gir1.2-gtk-4.0 librsvg2-common libqrencode4 iproute2` |
| Arch | `sudo pacman -S python python-gobject gtk4 librsvg qrencode iproute2` |

Extract the release and run the installer from the extracted folder.

```sh
./install.sh
~/.local/bin/conway
```

The x86-64 package includes the unmodified [official scrcpy Linux archive](https://github.com/Genymobile/scrcpy/releases/tag/v5.1) with ADB. The installer verifies its SHA-256 digest before unpacking. The source package downloads that same archive on x86-64 and needs curl, tar, gzip and sha256sum. On other architectures, install recent Android platform tools and scrcpy 3.1 or newer with its matching server on PATH. Run `./install.sh --system-tools` to use your own binaries on any architecture. The desktop launcher needs those tools on its PATH too.

The installer puts Conway in the per-user data directory, normally `~/.local/share/conway`, and adds an Applications entry and a command in `~/.local/bin`. It creates no system service. Exit Conway before reinstalling. To remove the default install, delete that app directory, the `~/.local/bin/conway` symlink, and the files `applications/io.conway.Mirror.desktop`, `icons/hicolor/scalable/apps/io.conway.Mirror.svg` and `icons/hicolor/256x256/apps/io.conway.Mirror.png` under the same data directory. Preferences live under `~/.config/conway` unless you set XDG_CONFIG_HOME. Removing the app does not revoke Android debugging authorizations.

## Pair your phone

For a step-by-step guide, open Conway on Android and choose **Connect → Pair via Wi-Fi** or **Use a USB cable**. The guide remembers your place. **Exit setup** takes you back to connection choices. Alerts are optional. You can also follow these instructions without the app.

![Android setup and scanner guide](previews/setup.png)

**Only authorize computers you trust.** Android debugging grants the computer access beyond the mirror, including a shell and file operations. Use a trusted local network. Never forward debugging ports to the public internet. View-only mode disables controls in this mirror and does not reduce ADB privileges.

1. On Android open **Settings → About phone**. Tap **Build number** seven times and confirm your PIN if asked. On Samsung, open **Software information** to find Build number. Search Settings for **Developer options**.
2. Choose Wi-Fi or USB below. Keep the phone unlocked during setup.
3. Select **Mirror** next to the correct device. Check its connection and serial when several phones are attached. A phone connected over both USB and Wi-Fi may appear twice.

### Wi-Fi on Android 11 and newer

1. Join the same trusted Wi-Fi on both devices. In Android Settings, open **Developer options** and switch on **Wireless debugging**. Approve the network.
2. Tap the words **Wireless debugging** beside the switch to see the pairing choices. If Conway still shows the previous step, choose **Next · Scan QR code**. Some phones hide switch status from apps.
3. On Linux, choose **Pair via Wi-Fi**. On Android, tap **Pair device with QR code** inside Wireless debugging. Scan the laptop code with that scanner. If two minutes pass, choose **New QR code**. Expanding **Find Developer options** keeps the same invitation open.
4. On the laptop, choose **Mirror** beside your phone. On a new connection Conway also sends the connection type to the installed companion so it can finish the matching setup guide. This works with notification sharing off.


If discovery fails, select **Use pairing code**. Open **Pair device with pairing code** on Android. Enter the IP address and port displayed in that dialog, including the colon, and its six-digit code. Leave the dialog open during pairing.

After pairing, Android normally reconnects automatically on the same network while Wireless debugging is enabled. If the phone is missing, choose **Local address** and enter **IP address & Port** from the main Wireless debugging screen. This port differs from the pairing port and may change on reconnect. Guest networks can block peer traffic or mDNS. Use USB if the network isolates devices.

### USB on Android 5 and newer

Enable **USB debugging**, plug in a data cable and approve the debugging prompt on your phone. Check the fingerprint before you trust a computer. If access is denied, install the distribution's Android USB udev rules and reconnect. Some manufacturers also require **USB debugging (Security settings)** for input control.

### Local connections only

Conway checks manual and discovered wireless addresses against Linux routes and interface subnets. Only directly attached private LAN addresses on physical Ethernet or Wi-Fi interfaces are accepted. Gateways, public addresses, tunnel interfaces and unverified network devices already in the local ADB list are excluded. USB and local Android emulators work independently of Wi-Fi. Some bridged or virtualized Linux setups will need USB. These checks govern Conway. Other tools using ADB still have their own behavior.

**Settings → Remember Wi-Fi phones** saves the Android discovery service name and phone model locally. Conway retries a remembered nearby phone at its current advertised port. The phone must still authorize the laptop. Use **Remove from list** for an offline entry to stop Conway retries for it. Revoke the pairing in Android to prevent ADB itself from reconnecting. Conway does not open a mirror automatically.

## Phone tools

* **Devices** shows each connected phone, battery, charging state and ADB response time. Multiple phones and app windows can run side by side. Response time includes Android processing and is not a video latency measurement.
* **Apps** searches installed launchable apps. Choose **New window** for a separate Android display or **Open on phone** to launch on the main screen. Apps that prohibit secondary displays, keep a single activity or protect video may require the main mirror. Separate app windows use the phone’s audio output.
* **Files** accepts dropped files or a file picker. It copies regular files to Android Downloads. Select **Save to laptop** to copy a phone download into Downloads/Conway. Drag the saved copy elsewhere with **Drag copy**. Conway keeps both copies on name conflicts. This panel lists visible files directly in Downloads. Dropping an APK on scrcpy’s mirror itself can start an Android installation, so use Files for transfers.
* **Record** starts a new mirror with a local MKV recording in Videos/Conway. If already mirroring, stop it before choosing Record. **Stop recording** finalizes the file. **Screenshot** saves a PNG of the main display in Pictures/Conway. These folders follow the desktop’s XDG directory settings.
* **Adaptive** on the desktop selects a starting quality using connection type and ADB response time. Repeated slow samples lower the wireless mirror to Economy. Sustained recovery restores Balanced. This briefly reopens the window. App windows and ongoing recordings keep their starting quality. Select a fixed profile for an uninterrupted session. The terminal selects quality at startup only.
* **To tray** appears with a compatible StatusNotifierItem host. Use it to keep Conway running while hidden. Choose Open Conway or Quit Conway from the tray menu. Without a tray host, minimize the window instead. Closing Conway stops its sessions.

### Optional Android companion

The Android 8+ preview APK ships inside the Linux package. You can install it before pairing for the guide. To set up alerts after pairing, open the Alerts tab on Android. If the companion is missing, install it from Linux. Under **Devices → Alerts**, select **Install & open companion**. On Android grant Conway notification access, return to Conway and enable sharing. Choose **Enable desktop alerts** on Linux for this phone. No notification access is needed for mirroring, apps, battery, files or recording.

Messages and incoming call notifications appear in Alerts while the phone is unlocked and connected. New items also use the desktop notification service when available. Reply where Android provides free-form input. For calls, **View phone** opens the main mirror. Answer and decline buttons depend on actions exposed by the calling app. Android can hide caller details or withhold actions. Calls use the phone’s microphone and audio. A notification action request only confirms handoff to Android.

Notification access is sensitive. The companion has no internet permission. Its Android provider checks for the authorized ADB shell. While sharing is enabled, other authorized debugging computers could also request alerts. The desktop stores a hash of the opted-in phone identifier, not a notification archive. Desktop notification history may retain previews. Use **Stop desktop alerts** on Linux and **Stop sharing** on Android, then revoke notification access to disable it. If Android restricts a sideloaded app, mirroring still works without this permission.

## Use the mirror

![Live emulator session](previews/session.png)

| Action | In the mirror window |
| --- | --- |
| Tap or swipe | Left-click or drag |
| Back | Right-click or left Alt + B |
| Home | Middle-click or left Alt + H |
| Recent apps | Left Alt + S |
| Fullscreen | Left Alt + F |
| Turn phone display off / on | Left Alt + O / left Alt + Shift + O |
| End the mirror | Close the window or use Stop mirroring |

**The phone screen goes dark by default** when an interactive main mirror starts. Keep using the phone from the laptop. This does not lock the phone, bypass a lock, keep it awake indefinitely or guarantee that a folded phone stays accessible. Use left Alt + Shift + O in the mirror to light the phone again. Disable **Settings → Darken phone screen while mirroring** to keep it lit next time. Existing saved choices are retained. Separate app windows and view-only sessions leave screen power unchanged.

**Settings** offers Adaptive, three fixed quality presets, view-only mode, phone audio, automatic clipboard sync, keeping the mirror on top and turning off the physical display while mirroring. Audio and clipboard sync start off. With sync enabled, copying text on Android updates the desktop clipboard and Ctrl + V in the mirror transfers desktop text to Android. Use left Alt + Shift + V to type clipboard text. Keep sync off when copying sensitive information. Some window managers ignore always-on-top. Audio requires Android 11 or newer and support in the app playing sound. Some phones restrict input. Protected media and secure screens may be blank. The phone still handles locks, permissions and biometrics.

**Stop mirroring** ends the scrcpy session. Conway uses the local ADB service, which can stay running for Android Studio or other tools. To end wireless access, disable Wireless debugging. To remove trust, open **Wireless debugging → Paired devices**, tap the laptop and choose **Forget**. For USB, unplug the phone and use **Revoke USB debugging authorizations** to clear approved computers.

## How it works

The [Android Debug Bridge](https://developer.android.com/tools/adb) handles discovery, pairing and device authorization. Conway uses [Android’s Wi-Fi QR format](https://android.googlesource.com/platform/packages/modules/adb/+/refs/heads/main/docs/dev/adb_wifi.md) and matches a fresh service name only while its pairing screen is open. Pairing secrets go to ADB on standard input. Conway saves mirror preferences locally. ADB manages its own keys. [scrcpy](https://github.com/Genymobile/scrcpy) runs a temporary component on the authorized phone, streams video and forwards input. Conway does not run an HTTP service, upload the screen or send analytics. Recording starts only on request.

## Terminal and development

```sh
conway devices
conway pair 192.168.1.5:38041
conway connect 192.168.1.5:40271
conway mirror
conway mirror SERIAL --view-only --quality Economy
```

Replace the example addresses and SERIAL with the values from your phone and device list. Use `./run` in a checkout with system ADB and scrcpy or an unpacked compatible runtime under `runtime/`. The CLI commands do not import GTK. Mirroring still needs a graphical display.

```sh
python3 -m unittest discover -s tests -v
PYTHONPATH=. dbus-run-session -- python3 tests/tray_check.py
PYTHONPATH=. dbus-run-session -- python3 tests/desktop_setup.py
# With adb on PATH, Conway installed on a test Android 11+ emulator,
# sharing and Wireless debugging off, and the emulator unlocked
python3 tests/android_setup.py emulator-5564
./pack.sh
```

The release script creates both archives and checksums under `dist/`. The bundled upstream archive includes its own license. Its [Linux build instructions and checksums](https://github.com/Genymobile/scrcpy/blob/v5.1/doc/linux.md) and [upstream source](https://github.com/Genymobile/scrcpy/tree/v5.1) are available from Genymobile.

To rebuild the optional APK, run `./android/build.sh` with a JDK 21, Android SDK platform android-37.0, build tools 37.0.0 and zip installed. The script creates a private development signing key under `.artifacts`. Keep that key for updates. Changing keys requires uninstalling the previous preview from the phone before installing the replacement. Use a dedicated protected release key before public distribution.

## Verification and limits

The 0.3 checks used Fedora 44 x86-64 and an Android 15 emulator. The Settings scanner accepted a Conway QR through the emulator camera. ADB completed pairing through an emulator port forward. This verifies the code format and pairing exchange. Physical LAN discovery still needs testing. The UI tests cover manual progress with Wireless debugging off, restart, Back, code fallback, USB, reconnect, optional alerts and simulated connection signals. During a live mirror the emulator reported the main screen off and the virtual display on. Mouse input and the display shortcut worked.

Earlier checks used the same environment. The initial pairing test used Android’s real wireless debugging services through local emulator forwards. The new local-only policy excludes loopback endpoints. A separate test decoded the rendered QR. The 0.2 tests exercised simultaneous app and mirror windows, recording, screenshots, battery, two-way file copies, the companion, simulated call alerts and a reply to a test Android app. The dialer withheld caller details and actions. Tray registration and menu behavior were checked using a test D-Bus watcher.

Physical USB, LAN discovery, network adaptation under real congestion, audio, multiple physical phones and compatibility with other Linux distributions still need device testing. GTK availability, tray hosts, notification permissions and Android manufacturer restrictions vary.
