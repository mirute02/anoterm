#!/usr/bin/env bash
# Sets up a throwaway SSH host for the screenshot run, on the machine that runs
# the emulator: a user, an sshd of its own on 127.0.0.1:2222, and two tmux
# sessions with the demo content from ./demo.
#
# Run as root, and only on a disposable machine. The workflow runs it on the
# build machine, which is deleted when the job ends. It creates a user, sets
# that user's password and replaces the user's ~/shop.
#
#   sudo tools/screenshots/demo-host.sh <file to write the demo password to>
set -euo pipefail

PASS_FILE="${1:?usage: demo-host.sh <file to write the demo password to>}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEMO_USER="${DEMO_USER:-dev}"
DEMO_PORT="${DEMO_PORT:-2222}"
HOME_DIR="/home/$DEMO_USER"

if [ "$(id -u)" != 0 ]; then
  echo "demo-host.sh: must run as root" >&2
  exit 1
fi

# What this prints is kept with the run's pictures, so a run that stops here
# can be understood afterwards.
say() { printf '%s %s\n' "$(date -u +%H:%M:%S)" "$*"; }

if [ "${DEMO_SKIP_INSTALL:-0}" != 1 ]; then
  export DEBIAN_FRONTEND=noninteractive
  # A package mirror that stops answering must not hold the run for as long as
  # the job may take: each call has a time limit and is tried again.
  apt_get() {
    timeout 240 apt-get -qq -o Acquire::Retries=2 -o Acquire::http::Timeout=20 \
      -o Acquire::https::Timeout=20 -o DPkg::Lock::Timeout=60 "$@"
  }
  say "refreshing the package lists"
  apt_get update || apt_get update || say "going on with the package lists that are here"
  for attempt in 1 2 3; do
    say "installing the packages, attempt $attempt"
    if apt_get install -y --no-install-recommends openssh-server tmux python3-matplotlib >/dev/null; then
      break
    fi
    if [ "$attempt" = 3 ]; then
      echo "demo-host.sh: could not install the packages" >&2
      exit 1
    fi
    timeout 120 dpkg --configure -a || true
  done
  say "the packages are in"
fi

id "$DEMO_USER" >/dev/null 2>&1 || useradd --create-home --shell /bin/bash "$DEMO_USER"
PASS="$(python3 -c 'import secrets; print(secrets.token_hex(8))')"
printf '%s:%s\n' "$DEMO_USER" "$PASS" | chpasswd
( umask 077; printf '%s' "$PASS" > "$PASS_FILE" )
chown "${SUDO_UID:-0}:${SUDO_GID:-0}" "$PASS_FILE"

# The demo project, and a prompt that does not show this machine's name.
# The helpers the run itself needs stay out of the project, which a picture may list.
rm -rf "$HOME_DIR/shop" "$HOME_DIR/.demo"
install -d "$HOME_DIR/shop" "$HOME_DIR/.demo"
cp -R "$HERE/demo/." "$HOME_DIR/shop/"
cp "$HERE/helpers/busy" "$HERE/helpers/calibrate" "$HOME_DIR/.demo/"
chmod +x "$HOME_DIR/shop/report.py" "$HOME_DIR/shop/deploy" "$HOME_DIR/.demo/busy" "$HOME_DIR/.demo/calibrate"
touch "$HOME_DIR/.hushlogin"
cat > "$HOME_DIR/.bash_profile" <<'PROFILE'
[ -f ~/.bashrc ] && . ~/.bashrc
PROFILE
cat > "$HOME_DIR/.bashrc" <<'BASHRC'
export LANG=C.UTF-8
export PATH="$HOME/bin:$PATH"
PS1='\[\e[32m\]dev@devbox\[\e[0m\]:\[\e[34m\]\w\[\e[0m\]\$ '
BASHRC
# The report draws its chart with matplotlib from the system's packages. Make
# `python3` in the demo user's shell an interpreter that can import it, even on
# a machine where another python3 comes first on the PATH.
PY=""
for candidate in /usr/bin/python3 /usr/bin/python3.*; do
  [[ "$candidate" =~ ^/usr/bin/python3(\.[0-9]+)?$ ]] || continue
  if "$candidate" -c 'import matplotlib' 2>/dev/null; then
    PY="$candidate"
    break
  fi
done
if [ -z "$PY" ]; then
  echo "demo-host.sh: no python3 on this machine can import matplotlib" >&2
  exit 1
fi
install -d "$HOME_DIR/bin"
ln -sf "$PY" "$HOME_DIR/bin/python3"
cat > "$HOME_DIR/.tmux.conf" <<'TMUX'
set -g default-terminal "screen-256color"
set -g allow-rename off
setw -g automatic-rename off
set -g status-left "[#S] "
set -g status-right " devbox "
TMUX
chown -R "$DEMO_USER:$DEMO_USER" "$HOME_DIR"
say "the demo user and its files are ready"

# An sshd of its own with a host key of its own, so that nothing of the
# machine's real one is used or shown.
install -d -m 0755 /run/sshd
rm -f /etc/ssh/demo_host_ed25519_key /etc/ssh/demo_host_ed25519_key.pub
ssh-keygen -q -t ed25519 -N '' -C demo -f /etc/ssh/demo_host_ed25519_key
cat > /etc/ssh/sshd_config_demo <<CONF
Port $DEMO_PORT
ListenAddress 127.0.0.1
HostKey /etc/ssh/demo_host_ed25519_key
PasswordAuthentication yes
KbdInteractiveAuthentication no
UsePAM yes
AllowUsers $DEMO_USER
PrintMotd no
PrintLastLog no
PidFile /run/sshd_demo.pid
CONF
/usr/sbin/sshd -t -f /etc/ssh/sshd_config_demo
if [ -f /run/sshd_demo.pid ] && kill -0 "$(cat /run/sshd_demo.pid)" 2>/dev/null; then
  kill "$(cat /run/sshd_demo.pid)"
  sleep 1
fi
/usr/sbin/sshd -f /etc/ssh/sshd_config_demo
say "sshd is listening on 127.0.0.1:$DEMO_PORT"

# Two sessions, so the window list has more than one thing to show.
#
# Started with an environment of their own. What this script was started with
# (on a build machine, the runner's own variables) must not reach the demo
# user's shells, where a picture could show it. tmux would also look for its
# configuration where XDG_CONFIG_HOME points, in a home it may not read, and
# open the first window on the error.
sudo -u "$DEMO_USER" -H env -i HOME="$HOME_DIR" USER="$DEMO_USER" LOGNAME="$DEMO_USER" \
  SHELL=/bin/bash LANG=C.UTF-8 PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
  bash -l <<'SESSIONS'
set -euo pipefail
cd "$HOME"
cd shop
if tmux kill-server 2>/dev/null; then sleep 1; fi   # a server from an earlier run
tmux -u new-session -d -s work -n shop -x 48 -y 36 -c "$HOME/shop"
tmux new-window -d -t work: -n server -c "$HOME/shop" \
  'python3 -m http.server 5173 --bind 127.0.0.1 --directory site'
tmux new-window -d -t work: -n tests -c "$HOME/shop" "$HOME/.demo/busy 3 test_checkout"
tmux new-session -d -s infra -n logs -x 48 -y 36 -c "$HOME/shop" "$HOME/.demo/busy 5 backup_shard"
tmux new-window -d -t infra: -n shell -c "$HOME"
tmux list-windows -a -F '#{session_name}:#{window_index} #{window_name}'
SESSIONS

echo "demo host ready: $DEMO_USER@127.0.0.1:$DEMO_PORT (from the emulator: 10.0.2.2:$DEMO_PORT)"
