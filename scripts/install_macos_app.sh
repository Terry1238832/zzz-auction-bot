#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="ZZZ Auction Bot.app"
APP_DIR="/Applications/$APP_NAME"
BUNDLE_ID="com.terry.zzz-auction-bot"
EXEC_NAME="ZZZAuctionBot"

echo "[PHAETHON] Project root: $ROOT"

# 1. Ensure Python 3.11+ venv with tkinter exists
if [ ! -x "$ROOT/.venv/bin/python" ]; then
  PY_BIN=""
  for cand in /usr/local/bin/python3.11 /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 \
              /opt/homebrew/bin/python3.11 /usr/local/bin/python3.12 /opt/homebrew/bin/python3.12 \
              /Library/Frameworks/Python.framework/Versions/3.14/bin/python3; do
    if [ -x "$cand" ] && "$cand" -c "import tkinter" >/dev/null 2>&1; then
      PY_BIN="$cand"
      break
    fi
  done
  if [ -z "$PY_BIN" ]; then
    echo "[ERROR] 未找到带 tkinter 的 Python 3.10+。请先安装 python.org 的 Python 3.11 (arm64/universal2)。" >&2
    exit 1
  fi
  echo "[PHAETHON] Creating .venv with $PY_BIN ..."
  "$PY_BIN" -m venv "$ROOT/.venv"
  "$ROOT/.venv/bin/python" -m pip install --upgrade pip
  "$ROOT/.venv/bin/pip" install -r "$ROOT/requirements.txt"
fi

# 2. Generate crisp 1024x1024 PHAETHON tactical dark + acid-lime macOS AppIcon
mkdir -p "$ROOT/assets"
ICONSET_DIR="$(mktemp -d /tmp/phaethon_icon.XXXXXX)/AppIcon.iconset"
mkdir -p "$ICONSET_DIR"

"$ROOT/.venv/bin/python" - "$ROOT/assets/AppIcon.png" "$ICONSET_DIR" <<'PYEOF'
import math, os, sys
from PIL import Image, ImageDraw, ImageFont

out_png = sys.argv[1]
iconset = sys.argv[2]

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)

# Outer macOS icon canvas margin (Apple HIG ~100px padding on 1024px)
pad = 96
rx = 196
box = [pad, pad, S - pad, S - pad]

# Soft drop shadow
shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
sd = ImageDraw.Draw(shadow)
sd.rounded_rectangle([pad, pad + 18, S - pad, S - pad + 18], radius=rx, fill=(0, 0, 0, 110))
img.alpha_composite(shadow)

# Rounded obsidian surface with subtle diagonal gradient
base = Image.new("RGBA", (S, S), (0, 0, 0, 0))
bd = ImageDraw.Draw(base)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle(box, radius=rx, fill=255)

grad = Image.new("RGBA", (S, S), (11, 14, 20, 255))
gd = ImageDraw.Draw(grad)
for y in range(pad, S - pad, 2):
    t = (y - pad) / float(S - 2 * pad)
    r = int(16 + (8 - 16) * t)
    g = int(22 + (11 - 22) * t)
    b = int(34 + (17 - 34) * t)
    gd.line([(pad, y), (S - pad, y)], fill=(r, g, b, 255), width=2)

# Subtle tactical grid inside icon
grid_col = (34, 46, 70, 95)
for x in range(pad + 64, S - pad, 84):
    gd.line([(x, pad), (x, S - pad)], fill=grid_col, width=2)
for y in range(pad + 64, S - pad, 84):
    gd.line([(pad, y), (S - pad, y)], fill=grid_col, width=2)

# Diagonal hazard stripe accent at top-right corner
lime = (212, 255, 0, 255)
lime_dim = (212, 255, 0, 38)
cyan = (56, 189, 248, 255)

for i in range(3):
    off = i * 44
    poly = [
        (S - pad - 220 + off, pad),
        (S - pad - 196 + off, pad),
        (S - pad, pad + 196 - off),
        (S - pad, pad + 220 - off),
    ]
    gd.polygon(poly, fill=(212, 255, 0, 55))

# Left vertical acid-lime tactical bar
gd.rounded_rectangle([pad + 54, pad + 72, pad + 78, S - pad - 72], radius=12, fill=lime)

# Crisp inner radial glow behind emblem
glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
gld = ImageDraw.Draw(glow)
cx, cy = 532, 470
for rad in range(300, 20, -14):
    alpha = int(14 * (1.0 - rad / 300.0) ** 2)
    gld.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=(212, 255, 0, alpha))
grad.alpha_composite(glow)

# Geometric ZZZ auction diamond / vault frame
frame_pts = [
    (cx, cy - 230),
    (cx + 230, cy),
    (cx, cy + 230),
    (cx - 230, cy),
]
gd.polygon(frame_pts, fill=(18, 24, 36, 235), outline=(52, 68, 102, 255))
# Thick neon diamond border
for k in range(-5, 6):
    pts_k = [
        (cx, cy - 230 - k),
        (cx + 230 + k, cy),
        (cx, cy + 230 + k),
        (cx - 230 - k, cy),
    ]
    gd.line(pts_k + [pts_k[0]], fill=lime if abs(k) <= 2 else (120, 148, 20, 120), width=3)

# Stylised auction gavel inside diamond (clean modern geometric vector)
angle = math.radians(-38)
ca, sa = math.cos(angle), math.sin(angle)
def rot(px, py):
    return (cx + px * ca - py * sa, cy + px * sa + py * ca)

def rot_rect(x0, y0, x1, y1, fill):
    gd.polygon([rot(x0, y0), rot(x1, y0), rot(x1, y1), rot(x0, y1)], fill=fill)

# Gavel handle
rot_rect(-18, -10, 18, 155, (241, 245, 249, 255))
# Gavel head
rot_rect(-96, -86, 96, -12, lime)
# Gavel caps
rot_rect(-112, -96, -84, -2, (241, 245, 249, 255))
rot_rect(84, -96, 112, -2, (241, 245, 249, 255))
# Strike base bar (bottom center inside diamond)
gd.rounded_rectangle([cx - 95, cy + 122, cx + 95, cy + 148], radius=12, fill=cyan)

# Bottom tactical badge bar: "PHAETHON // 3.4"
gd.rounded_rectangle([pad + 114, S - pad - 150, S - pad - 68, S - pad - 76], radius=18, fill=(23, 30, 46, 245), outline=(52, 68, 102, 255), width=3)
# Status dot
gd.ellipse([pad + 146, S - pad - 125, pad + 170, S - pad - 101], fill=lime)

font = None
for fp in (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/SFNSMono.ttf",
    "/System/Library/Fonts/Menlo.ttc",
    "/System/Library/Fonts/Helvetica.ttc",
):
    if os.path.exists(fp):
        try:
            font = ImageFont.truetype(fp, 44)
            break
        except Exception:
            pass
if font is None:
    font = ImageFont.load_default()
gd.text((pad + 194, S - pad - 136), "PHAETHON", fill=(241, 245, 249, 255), font=font)
gd.text((S - pad - 184, S - pad - 136), "ZZZ", fill=lime, font=font)

base.paste(grad, (0, 0), mask)
# Subtle bright bezel rim
rim = Image.new("RGBA", (S, S), (0, 0, 0, 0))
rd = ImageDraw.Draw(rim)
rd.rounded_rectangle(box, radius=rx, outline=(62, 82, 118, 210), width=5)
base.alpha_composite(rim)

img.alpha_composite(base)
img.save(out_png)

for sz in (16, 32, 128, 256, 512):
    im1 = img.resize((sz, sz), Image.LANCZOS)
    im1.save(os.path.join(iconset, f"icon_{sz}x{sz}.png"))
    im2 = img.resize((sz * 2, sz * 2), Image.LANCZOS)
    im2.save(os.path.join(iconset, f"icon_{sz}x{sz}@2x.png"))
PYEOF

iconutil -c icns "$ICONSET_DIR" -o "$ROOT/assets/AppIcon.icns"
rm -rf "$(dirname "$ICONSET_DIR")"

# 3. Assemble /Applications/ZZZ Auction Bot.app bundle
TMP_APP="$(mktemp -d /tmp/phaethon_app.XXXXXX)/$APP_NAME"
mkdir -p "$TMP_APP/Contents/MacOS"
mkdir -p "$TMP_APP/Contents/Resources/zh-Hans.lproj"
mkdir -p "$TMP_APP/Contents/Resources/en.lproj"

cp "$ROOT/assets/AppIcon.icns" "$TMP_APP/Contents/Resources/AppIcon.icns"

cat > "$TMP_APP/Contents/Resources/zh-Hans.lproj/InfoPlist.strings" <<'EOF'
"CFBundleDisplayName" = "绝区零拍卖助手";
"CFBundleName" = "绝区零拍卖助手";
EOF

cat > "$TMP_APP/Contents/Resources/en.lproj/InfoPlist.strings" <<'EOF'
"CFBundleDisplayName" = "ZZZ Auction Bot";
"CFBundleName" = "ZZZ Auction Bot";
EOF

cat > "$TMP_APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDevelopmentRegion</key>
	<string>zh-Hans</string>
	<key>CFBundleDisplayName</key>
	<string>绝区零拍卖助手</string>
	<key>CFBundleExecutable</key>
	<string>${EXEC_NAME}</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleIdentifier</key>
	<string>${BUNDLE_ID}</string>
	<key>CFBundleInfoDictionaryVersion</key>
	<string>6.0</string>
	<key>CFBundleLocalizations</key>
	<array>
		<string>zh-Hans</string>
		<string>en</string>
	</array>
	<key>CFBundleName</key>
	<string>ZZZ Auction Bot</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>2.0.0</string>
	<key>CFBundleVersion</key>
	<string>71</string>
	<key>LSMinimumSystemVersion</key>
	<string>13.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSAccessibilityUsageDescription</key>
	<string>用于在全自动托管模式下向「云·绝区零」发送鼠标点击与快捷键控制。</string>
	<key>NSHighResolutionCapable</key>
	<true/>
	<key>NSLocalNetworkUsageDescription</key>
	<string>用于启动局域网只读监控网页（手机扫码查看收益与实时进度）。</string>
	<key>NSRequiresAquaSystemAppearance</key>
	<false/>
	<key>NSScreenCaptureUsageDescription</key>
	<string>用于实时截取「云·绝区零」拍卖大亨窗口画面并进行离线 OCR 识图。</string>
</dict>
</plist>
EOF

# 4. Compile tiny native Mach-O launcher so macOS TCC binds permissions cleanly to this .app
LAUNCHER_SRC="$(mktemp /tmp/zzz_launcher.XXXXXX.c)"
cat > "$LAUNCHER_SRC" <<'CEOF'
#include <errno.h>
#include <fcntl.h>
#include <libproc.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static volatile pid_t g_child = 0;

static void forward_sig(int sig) {
    if (g_child > 0) {
        kill(g_child, sig);
    }
}

static void show_alert(const char *msg) {
    char cmd[1024];
    snprintf(
        cmd, sizeof(cmd),
        "/usr/bin/osascript -e 'display alert \"绝区零拍卖助手启动失败\" message \"%s\" as critical' >/dev/null 2>&1",
        msg
    );
    (void)system(cmd);
}

static int bring_existing_to_front(const char *pid_file) {
    FILE *fp = fopen(pid_file, "r");
    if (!fp) return 0;
    long pid = 0;
    if (fscanf(fp, "%ld", &pid) != 1 || pid <= 1) {
        fclose(fp);
        return 0;
    }
    fclose(fp);
    if (kill((pid_t)pid, 0) == 0) {
        char pbuf[PROC_PIDPATHINFO_MAXSIZE];
        int plen = proc_pidpath((int)pid, pbuf, sizeof(pbuf));
        if (plen <= 0 || (strstr(pbuf, "python") == NULL && strstr(pbuf, "Python") == NULL)) {
            return 0;
        }
        char cmd[256];
        snprintf(
            cmd, sizeof(cmd),
            "/usr/bin/osascript -e 'tell application \"System Events\" to set frontmost of first process whose unix id is %ld to true' >/dev/null 2>&1",
            pid
        );
        (void)system(cmd);
        return 1;
    }
    return 0;
}

int main(int argc, char **argv) {
    const char *root = ZZZ_PROJECT_ROOT;
    char py_path[1024];
    char main_path[1024];
    char data_dir[1024];
    char log_path[1024];
    char pid_path[1024];

    snprintf(py_path, sizeof(py_path), "%s/.venv/bin/python", root);
    snprintf(main_path, sizeof(main_path), "%s/main.py", root);
    snprintf(data_dir, sizeof(data_dir), "%s/data", root);
    snprintf(log_path, sizeof(log_path), "%s/data/app_launch.log", root);
    snprintf(pid_path, sizeof(pid_path), "%s/data/.hud.pid", root);

    if (access(py_path, X_OK) != 0) {
        show_alert("未找到 .venv/bin/python，请在项目目录重新运行 ./scripts/install_macos_app.sh。");
        return 1;
    }
    if (access(main_path, R_OK) != 0) {
        show_alert("未找到 main.py，请检查项目目录是否被移动。");
        return 1;
    }

    mkdir(data_dir, 0755);
    if (bring_existing_to_front(pid_path)) {
        return 0;
    }

    if (chdir(root) != 0) {
        show_alert("无法切换到项目目录。");
        return 1;
    }

    int log_fd = open(log_path, O_CREAT | O_WRONLY | O_APPEND, 0644);
    if (log_fd >= 0) {
        dup2(log_fd, STDOUT_FILENO);
        dup2(log_fd, STDERR_FILENO);
        close(log_fd);
    }

    setenv("PYTHONUNBUFFERED", "1", 1);
    setenv("LC_ALL", "en_US.UTF-8", 1);
    setenv("LANG", "en_US.UTF-8", 1);

    signal(SIGTERM, forward_sig);
    signal(SIGINT, forward_sig);
    signal(SIGHUP, forward_sig);

    int max_args = argc + 4;
    char **child_argv = (char **)calloc((size_t)max_args, sizeof(char *));
    if (!child_argv) return 1;
    int idx = 0;
    child_argv[idx++] = py_path;
    child_argv[idx++] = main_path;
    for (int i = 1; i < argc; i++) {
        // Ignore macOS LaunchServices -psn_* argument
        if (strncmp(argv[i], "-psn_", 5) == 0) continue;
        child_argv[idx++] = argv[i];
    }
    child_argv[idx] = NULL;

    int exit_code = 0;
    while (1) {
        pid_t child = 0;
        int rc = posix_spawn(&child, py_path, NULL, NULL, child_argv, environ);
        if (rc != 0) {
            fprintf(stderr, "[ZZZAuctionBot] posix_spawn failed: %s\n", strerror(rc));
            show_alert("启动 Python 进程失败，请查看 data/app_launch.log。");
            exit_code = 1;
            break;
        }
        g_child = child;
        FILE *pf = fopen(pid_path, "w");
        if (pf) {
            fprintf(pf, "%ld\n", (long)child);
            fclose(pf);
        }
        int status = 0;
        while (waitpid(child, &status, 0) < 0 && errno == EINTR) {}
        g_child = 0;
        unlink(pid_path);

        if (WIFEXITED(status)) {
            exit_code = WEXITSTATUS(status);
            if (exit_code == 42) {
                usleep(1500000);
                continue;
            }
            if (exit_code != 0) {
                fprintf(stderr, "[ZZZAuctionBot] exited with code %d\n", exit_code);
            }
            break;
        }
        break;
    }

    free(child_argv);
    return exit_code;
}
CEOF

clang -O2 -Wall -Wextra "-DZZZ_PROJECT_ROOT=\"$ROOT\"" "$LAUNCHER_SRC" -o "$TMP_APP/Contents/MacOS/$EXEC_NAME"
rm -f "$LAUNCHER_SRC"
chmod +x "$TMP_APP/Contents/MacOS/$EXEC_NAME"

# 5. Ad-hoc sign with stable bundle identifier so TCC permissions persist cleanly
codesign --force --deep --sign - --identifier "$BUNDLE_ID" "$TMP_APP"

# 6. Install to /Applications (replace old version cleanly)
rm -rf "$APP_DIR"
mv "$TMP_APP" "$APP_DIR"
rm -rf "$(dirname "$TMP_APP")"

# Refresh LaunchServices metadata for Spotlight & icon cache
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$APP_DIR" >/dev/null 2>&1 || true

# Ensure double-click .command scripts are executable
chmod +x "$ROOT/start_bot_mac.command" "$ROOT/start_bot_supervisor_mac.command" "$ROOT/scripts/install_macos_app.sh"

# Optional CLI symlink in ~/.local/bin if directory exists or create it
mkdir -p "$HOME/.local/bin"
ln -sf "$ROOT/start_bot_mac.command" "$HOME/.local/bin/zzz-auction-bot"

echo "[PHAETHON] Installed successfully -> $APP_DIR (Display name: 绝区零拍卖助手)"
echo "[PHAETHON] CLI shortcut -> $HOME/.local/bin/zzz-auction-bot"
