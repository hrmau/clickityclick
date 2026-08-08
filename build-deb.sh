#!/bin/bash
# Rebuilds clickityclick_<version>_all.deb from clickityclick.py in this directory.
# Usage: ./build-deb.sh [version]
set -euo pipefail

PKG="clickityclick"          # Debian package name - must stay lowercase
APPNAME="Clickityclick"      # display name in the app grid
SRC="$(cd "$(dirname "$0")" && pwd)"

# Version comes from __version__ in the Python source, so the number shown in
# the app window and the number apt records can never disagree.
VERSION="${1:-$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$SRC/$PKG.py")}"
if [ -z "$VERSION" ]; then
    echo "Could not read __version__ from $PKG.py" >&2
    exit 1
fi
STAGE="$(mktemp -d)"
ROOT="$STAGE/$PKG"
trap 'rm -rf "$STAGE"' EXIT

if [ ! -f "$SRC/$PKG.py" ]; then
    echo "$PKG.py not found next to this script." >&2
    exit 1
fi

for d in DEBIAN usr/bin usr/share/applications usr/lib/udev/rules.d \
         usr/share/icons/hicolor/scalable/apps usr/share/doc/$PKG; do
    mkdir -p "$ROOT/$d"
done

install -m 755 "$SRC/$PKG.py" "$ROOT/usr/bin/$PKG"

cat > "$ROOT/DEBIAN/control" <<EOF
Package: $PKG
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.10), python3-tk, python3-evdev, python3-gi, gir1.2-glib-2.0
Maintainer: harimau <hrmau@users.noreply.github.com>
Homepage: https://github.com/hrmau/clickityclick
Description: Configurable autoclicker with a global toggle hotkey
 A small utility that clicks the mouse at a fixed rate until stopped.
 The rate can be set in clicks per second or per minute and the mouse
 button is selectable.
 .
 Clicks are emitted through a uinput virtual mouse, so they work on both
 Wayland and X11 with no Remote Desktop portal prompt. The toggle hotkey
 is registered with GNOME as a custom keyboard shortcut.
EOF

cat > "$ROOT/usr/share/applications/$PKG.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=$APPNAME
GenericName=Mouse Autoclicker
Comment=Click the mouse repeatedly at a configurable rate
Exec=/usr/bin/$PKG
Icon=$PKG
Terminal=false
Categories=Utility;
Keywords=click;mouse;automation;macro;repeat;autoclicker;
StartupNotify=true
StartupWMClass=$APPNAME
EOF

cat > "$ROOT/usr/share/icons/hicolor/scalable/apps/$PKG.svg" <<'EOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">
  <rect x="1.5" y="1.5" width="61" height="61" fill="#FF6FA5" stroke="#141414" stroke-width="3"/>
  <path d="M52 50 C60 50 60 40 54 40" fill="none" stroke="#141414" stroke-width="3.5" stroke-linecap="round"/>
  <g stroke="#141414" stroke-width="3.5" stroke-linejoin="round">
    <circle cx="16" cy="17" r="8.5" fill="#FFC93C"/>
    <circle cx="48" cy="17" r="8.5" fill="#FFC93C"/>
    <path d="M32 12 C43 12 49 22 49 34 C49 46 42 54 32 54 C22 54 15 46 15 34 C15 22 21 12 32 12 Z" fill="#FFF3DC"/>
    <path d="M32 12 L32 28" fill="none"/>
    <rect x="28.5" y="28" width="7" height="9" rx="3.5" fill="#FFC93C"/>
  </g>
  <circle cx="23" cy="30" r="3.2" fill="#141414"/>
  <circle cx="41" cy="30" r="3.2" fill="#141414"/>
  <g stroke="#141414" stroke-width="2.6" stroke-linecap="round">
    <path d="M20 42 L11 40"/><path d="M20 46 L12 47"/>
    <path d="M44 42 L53 40"/><path d="M44 46 L52 47"/>
  </g>
</svg>
EOF

cat > "$ROOT/usr/lib/udev/rules.d/60-clickityclick.rules" <<'EOF'
# Clickityclick: grant the locally logged-in user access to /dev/uinput so the
# app can create a virtual mouse without root and without group membership.
# The 60- prefix matters: this must run before 73-seat-late.rules, which is
# what actually turns the uaccess tag into an ACL.
KERNEL=="uinput", SUBSYSTEM=="misc", TAG+="uaccess", OPTIONS+="static_node=uinput"
EOF

cat > "$ROOT/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -f /usr/share/icons/hicolor || true
fi

# Make sure the uinput module is present now and after every reboot.
echo uinput > /etc/modules-load.d/clickityclick.conf
modprobe uinput 2>/dev/null || true

# Apply the new udev rule immediately so no reboot or logout is needed.
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
    udevadm trigger --subsystem-match=misc --sysname-match=uinput || true
fi
exit 0
EOF

cat > "$ROOT/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -f /usr/share/icons/hicolor || true
fi
if [ "$1" = "purge" ]; then
    rm -f /etc/modules-load.d/clickityclick.conf
fi
exit 0
EOF

chmod 755 "$ROOT/DEBIAN/postinst" "$ROOT/DEBIAN/postrm"

printf '%s\nCopyright 2026 harimau\nLicense: MIT\n' "$APPNAME" \
    > "$ROOT/usr/share/doc/$PKG/copyright"

printf '%s (%s) noble; urgency=low\n\n  * Build.\n\n -- harimau <hrmau@users.noreply.github.com>  %s\n' \
    "$PKG" "$VERSION" "$(date -R)" | gzip -9n \
    > "$ROOT/usr/share/doc/$PKG/changelog.Debian.gz"

find "$ROOT" -type d -exec chmod 755 {} +
chmod 644 "$ROOT/usr/lib/udev/rules.d/60-clickityclick.rules" \
          "$ROOT/DEBIAN/control" \
          "$ROOT/usr/share/applications/$PKG.desktop" \
          "$ROOT/usr/share/icons/hicolor/scalable/apps/$PKG.svg" \
          "$ROOT/usr/share/doc/$PKG/copyright" \
          "$ROOT/usr/share/doc/$PKG/changelog.Debian.gz"

OUT="$SRC/${PKG}_${VERSION}_all.deb"
dpkg-deb --root-owner-group --build "$ROOT" "$OUT"
echo "Built: $OUT"
