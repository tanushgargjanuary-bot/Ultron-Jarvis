#!/usr/bin/env bash
set -Eeuo pipefail

REPORT="${1:-verification/proof-gate.json}"
mkdir -p "$(dirname "$REPORT")"
export REPORT

timeout -k 10 240s xvfb-run -a dbus-run-session -- bash -Eeuo pipefail -c '
  set -Eeuo pipefail
  export GTK_A11Y=1 GDK_BACKEND=x11
  export ULTRON_CI_VIRTUAL_AUDIO=1 ULTRON_STT_MODEL=base
  unset NO_AT_BRIDGE
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/tmp/ultron-runtime}"
  mkdir -p "$XDG_RUNTIME_DIR"
  chmod 700 "$XDG_RUNTIME_DIR"

  pulseaudio --start --exit-idle-time=-1 --disable-shm=true --log-target=file:/tmp/ultron-pulseaudio.log
  for attempt in $(seq 1 20); do
    if pactl info >/dev/null 2>&1; then break; fi
    sleep 1
  done
  pactl info >/dev/null
  pactl unload-module module-suspend-on-idle >/dev/null 2>&1 || true
  pactl load-module module-null-sink sink_name=ultron_ci sink_properties=device.description=ULTRON_CI >/dev/null
  pactl set-default-sink ultron_ci
  pactl set-default-source ultron_ci.monitor
  pactl suspend-sink ultron_ci 0 >/dev/null 2>&1 || true
  pactl suspend-source ultron_ci.monitor 0 >/dev/null 2>&1 || true
  pactl set-sink-mute ultron_ci 0 >/dev/null 2>&1 || true
  pactl set-source-mute ultron_ci.monitor 0 >/dev/null 2>&1 || true
  export PULSE_SINK=ultron_ci PULSE_SOURCE=ultron_ci.monitor

  openbox --sm-disable >/tmp/ultron-openbox.log 2>&1 &
  wm_pid=$!
  for attempt in $(seq 1 20); do
    if wmctrl -m >/dev/null 2>&1; then break; fi
    sleep 1
  done
  if ! wmctrl -m >/dev/null 2>&1; then
    echo "Openbox did not become available" >&2
    cat /tmp/ultron-openbox.log >&2 || true
    exit 1
  fi

  /usr/bin/python3 tests/fixtures/atspi_fixture.py >/tmp/ultron-atspi-fixture.log 2>&1 &
  fixture_pid=$!
  cleanup() {
    kill "$fixture_pid" "$wm_pid" >/dev/null 2>&1 || true
    pulseaudio -k >/dev/null 2>&1 || true
  }
  trap cleanup EXIT

  fixture_window=""
  for attempt in $(seq 1 30); do
    fixture_window="$(xdotool search --name "ULTRON CI Accessibility Fixture" 2>/dev/null | head -n 1 || true)"
    if [ -n "$fixture_window" ]; then break; fi
    sleep 1
  done
  if [ -z "$fixture_window" ]; then
    echo "GTK fixture window did not appear in the X11 window tree" >&2
    wmctrl -l >&2 || true
    xwininfo -root -tree >&2 || true
    cat /tmp/ultron-openbox.log /tmp/ultron-atspi-fixture.log >&2 || true
    exit 1
  fi
  xdotool windowmap "$fixture_window"
  xdotool windowraise "$fixture_window"
  wmctrl -ia "$fixture_window" || xdotool windowfocus "$fixture_window"
  sleep 1
  xprop -root _NET_ACTIVE_WINDOW
  python -u scripts/verify_atspi.py --app "ULTRON CI Accessibility Fixture" --depth 6
  echo "--- audio route diagnostics ---"
  pactl info | grep -E "Server Name|Default Sink|Default Source|Sample Specification" || true
  pactl list short sinks || true
  pactl list short sources || true
  timeout -k 2 8s python -u -c "import sounddevice as sd, numpy as np; print('hostapis:', sd.query_hostapis()); print('devices:', [(i, d['name'], d['max_input_channels'], d['max_output_channels']) for i, d in enumerate(sd.query_devices())])" || echo "audio query failed/timed out"
  timeout -k 2 8s python -u -c "import sounddevice as sd, numpy as np; buf = (np.zeros(4800, dtype=np.int16)).tobytes(); st = sd.RawOutputStream(samplerate=24000, channels=1, dtype='int16', blocksize=1024, latency='high', device='pulse'); st.start(); st.write(buf); st.stop(); st.close(); print('RawOutputStream OK')" || echo "RawOutputStream failed/timed out"
  python -u -X faulthandler scripts/proof_gate.py --json "$REPORT"
'
rc=$?
cat /tmp/ultron-pulseaudio.log >&2 || true
pkill -x Xvfb >/dev/null 2>&1 || true
pkill -x pulseaudio >/dev/null 2>&1 || true
exit "$rc"
