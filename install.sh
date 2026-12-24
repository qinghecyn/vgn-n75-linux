#!/bin/bash
# SPDX-License-Identifier: LicenseRef-MITNC-1.0
# 安装 VGN N75 灯效控制：udev 规则 + 图标 + 应用菜单/桌面入口
# 用法: bash install.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
RUN_USER="${SUDO_USER:-$USER}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
APPS_DIR="$RUN_HOME/.local/share/applications"
ICON_DIR="$RUN_HOME/.local/share/icons/hicolor/scalable/apps"

if [ "$(id -u)" -eq 0 ]; then
    DESKTOP_DIR="$(sudo -u "$RUN_USER" xdg-user-dir DESKTOP 2>/dev/null || true)"
else
    DESKTOP_DIR="$(xdg-user-dir DESKTOP 2>/dev/null || true)"
fi
if [ -z "$DESKTOP_DIR" ] || [ ! -d "$DESKTOP_DIR" ]; then
    if [ -d "$RUN_HOME/桌面" ]; then
        DESKTOP_DIR="$RUN_HOME/桌面"
    else
        DESKTOP_DIR="$RUN_HOME/Desktop"
    fi
fi

SUDO=""
if [ "$(id -u)" -ne 0 ]; then
    SUDO="sudo"
fi

echo "[1/3] 安装 udev 规则（需要 sudo）..."
$SUDO install -m 644 "$PROJECT_DIR/99-vgn-n75.rules" /etc/udev/rules.d/99-vgn-n75.rules
$SUDO udevadm control --reload-rules
$SUDO udevadm trigger --action=change --subsystem-match=hidraw

echo "[2/3] 安装图标和桌面入口..."
if [ "$(id -u)" -eq 0 ]; then
    install -d -o "$RUN_USER" "$APPS_DIR" "$ICON_DIR" "$DESKTOP_DIR"
else
    install -d "$APPS_DIR" "$ICON_DIR" "$DESKTOP_DIR"
fi
install -m 644 "$PROJECT_DIR/vgn-n75.svg" "$ICON_DIR/vgn-n75.svg"

cat > "$APPS_DIR/vgn-n75-gui.desktop" <<EOF
[Desktop Entry]
Type=Application
Version=1.0
Name=VGN N75 灯效
Name[en]=VGN N75 Lighting
Comment=控制 VGN N75 RGB 键盘的灯效
Exec=python3 "$PROJECT_DIR/vgn_n75_gui.py"
Path=$PROJECT_DIR
Icon=vgn-n75
Terminal=false
Categories=Settings;HardwareSettings;
Keywords=keyboard;rgb;vgn;n75;灯效;键盘;
StartupNotify=true
EOF

install -m 755 "$APPS_DIR/vgn-n75-gui.desktop" "$DESKTOP_DIR/vgn-n75-gui.desktop"

if [ "$(id -u)" -eq 0 ] && [ "$RUN_USER" != "root" ]; then
    chown "$RUN_USER": "$ICON_DIR/vgn-n75.svg" "$APPS_DIR/vgn-n75-gui.desktop" \
        "$DESKTOP_DIR/vgn-n75-gui.desktop" 2>/dev/null || true
fi

gtk-update-icon-cache -q -t "$ICON_DIR/../.." 2>/dev/null || true
update-desktop-database "$APPS_DIR" 2>/dev/null || true

echo "[3/3] 完成。"
echo "从应用菜单/桌面打开「VGN N75 灯效」，或运行: python3 \"$PROJECT_DIR/vgn_n75_gui.py\""
