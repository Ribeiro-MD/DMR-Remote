#!/usr/bin/env bash
# Instala a app DMR Remote no Arch (corre como o teu utilizador, nao como root)
set -e
cd "$(dirname "$0")"

sudo pacman -S --needed python-aiohttp python-cryptography qrencode tk playerctl wireplumber

# remove o servico antigo (versao que corria sempre em fundo)
if systemctl --user list-unit-files dmr-remote.service &>/dev/null; then
    systemctl --user disable --now dmr-remote 2>/dev/null || true
    rm -f ~/.config/systemd/user/dmr-remote.service
    systemctl --user daemon-reload
fi

# deixa a app ligar e desligar o Tailscale sem root
if command -v tailscale &>/dev/null; then
    sudo tailscale set --operator="$USER"
fi

# deixa a app escrever nas abas do Konsole (sendText por D-Bus)
kwriteconfig6 --file konsolerc --group KonsoleWindow --key EnableSecuritySensitiveDBusAPI true

mkdir -p ~/.local/bin ~/.local/share/applications ~/.local/share/icons/hicolor/scalable/apps
cp dmr-remote.py dmr-mcp.py ~/.local/bin/
chmod +x ~/.local/bin/dmr-remote.py ~/.local/bin/dmr-mcp.py
sed "s|%h|$HOME|" dmr-remote.desktop > ~/.local/share/applications/dmr-remote.desktop
cp dmr-remote.svg ~/.local/share/icons/hicolor/scalable/apps/
gtk-update-icon-cache -q ~/.local/share/icons/hicolor 2>/dev/null || true

# atalho no ambiente de trabalho
DESKTOP_DIR=$(xdg-user-dir DESKTOP 2>/dev/null || echo ~/Desktop)
if [ -d "$DESKTOP_DIR" ]; then
    cp ~/.local/share/applications/dmr-remote.desktop "$DESKTOP_DIR/"
    chmod +x "$DESKTOP_DIR/dmr-remote.desktop"
fi

if command -v claude &>/dev/null; then
    ./registar-mcp.sh
fi

echo "Installed. Look for \"DMR Remote\" in the KDE menu."
