#!/bin/sh
# Install in a private virtual environment; no sudo or system-Python changes.
set -eu
project_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
install_dir="$HOME/.local/share/geotag"
python3 -m venv "$install_dir/venv"
"$install_dir/venv/bin/python" -m pip install --upgrade pip
"$install_dir/venv/bin/python" -m pip install "$project_dir"
if [ -d /opt/homebrew/bin ] && [ -w /opt/homebrew/bin ]; then
    command_dir=/opt/homebrew/bin
else
    command_dir="$HOME/.local/bin"
    mkdir -p "$command_dir"
fi
destination="$command_dir/geotag"
target="$install_dir/venv/bin/geotag"
if [ -e "$destination" ] || [ -L "$destination" ]; then
    if [ "$(readlink "$destination" 2>/dev/null || true)" != "$target" ]; then
        printf '发现已有命令，未覆盖：%s\n新命令可直接运行：%s\n' "$destination" "$target"
        exit 1
    fi
else
    ln -s "$target" "$destination"
fi
printf '安装成功：%s\n用法：geotag "轨迹.gpx" "照片文件夹"\n' "$destination"
case ":$PATH:" in
    *":$command_dir:"*) ;;
    *) printf '请将此行加到 shell 配置中：export PATH="%s:$PATH"\n' "$command_dir" ;;
esac
if ! command -v exiftool >/dev/null 2>&1; then
    printf '还需要 ExifTool；macOS 上可运行：brew install exiftool\n'
fi
